"""Configuration de l'Edge, validée au démarrage (une erreur de règle doit se voir tout de suite)."""

from __future__ import annotations

import os
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from supext.common.config import load_yaml
from supext.common.models import Status

Channel = Literal["email", "sms", "teams"]


class Contact(BaseModel):
    id: str
    name: str
    email: str | None = None
    phone: str | None = None  # format international : +33612345678


class Group(BaseModel):
    members: list[str] = Field(default_factory=list)
    teams_webhook: str | None = None  # URL d'un flux Teams « Workflows »


class Match(BaseModel):
    """Filtre de contrôles. Les motifs acceptent les jokers * et ?."""

    source: str | None = None
    category: str | None = None
    key: str | None = None
    name: str | None = None
    checks: list[str] | None = None  # liste exacte de « source/clé » (règles créées dans l'interface)
    min_status: Status = Status.CRITICAL


class Step(BaseModel):
    after_minutes: float = 0  # délai depuis l'ouverture de l'alerte
    groups: list[str]
    channels: list[Channel]


class Rule(BaseModel):
    name: str
    match: Match = Field(default_factory=Match)
    for_minutes: float = 0  # l'état doit durer au moins ce temps avant d'alerter (anti-faux positifs)
    steps: list[Step]
    notify_recovery: bool = True


class Repere(BaseModel):
    """Petit feu affiché en haut de l'accueil (vues simple et expert).

    switch : nom exact d'un switch de l'indicateur réseau (vert = en ligne) ;
    motif  : texte cherché dans le nom ou l'alias de tous les switchs (ex. « linkt ») : vert si tous
             sont en ligne, orange si certains sont hors ligne, rouge si aucun ne répond.
    """

    nom: str
    switch: str | None = None
    motif: str | None = None

    @model_validator(mode="after")
    def _un_seul(self) -> "Repere":
        if bool(self.switch) == bool(self.motif):
            raise ValueError(f"Repère {self.nom!r} : indiquer « switch » ou « motif » (un seul des deux)")
        return self


# Feux affichés par défaut ; modifiables avec `reperes:` dans edge.yaml.
REPERES_PAR_DEFAUT = [
    Repere(nom="Robespierre", switch="SW-ROB-1ET-LTA-01"),
    Repere(nom="GIPC", switch="SW-GIPC-01"),
    Repere(nom="Mairie", switch="COEUR"),
    Repere(nom="LinkT", motif="linkt"),
]


BREVO_SMTP_HOST = "smtp-relay.brevo.com"


class EmailSettings(BaseModel):
    """Passerelle SMTP. provider « brevo » : relais Brevo (smtp-relay.brevo.com:587, STARTTLS),
    identifiant = login SMTP Brevo, mot de passe = clé SMTP (pas la clé API), expéditeur vérifié dans Brevo."""
    provider: Literal["smtp", "brevo"] = "smtp"
    host: str = ""
    port: int = 587
    starttls: bool = True
    ssl: bool = False
    username: str | None = None
    password: str | None = None
    sender: str
    sender_name: str | None = None

    @model_validator(mode="after")
    def _brevo(self) -> "EmailSettings":
        if self.provider == "brevo" and not self.host:
            self.host = BREVO_SMTP_HOST
        if not self.host:
            raise ValueError("notifiers.email.host manquant")
        return self


class SmsSettings(BaseModel):
    provider: Literal["frizbi", "ovh", "http", "console"] = "console"
    # Frizbi (lesmsagile.net), le fournisseur utilisé par APM
    api_url: str = "https://apiv2.lesmsagile.net"
    login: str | None = None
    password: str | None = None
    tpoa: bool = True  # émetteur personnalisé (sender)
    # OVH
    endpoint: str = "https://eu.api.ovh.com/1.0"
    application_key: str | None = None
    application_secret: str | None = None
    consumer_key: str | None = None
    service_name: str | None = None
    sender: str | None = None
    # Fournisseur HTTP générique : POST JSON {"to": ..., "message": ...}
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)


class NotifierSettings(BaseModel):
    email: EmailSettings | None = None
    sms: SmsSettings = Field(default_factory=SmsSettings)

    @model_validator(mode="after")
    def _brevo_depuis_env(self) -> "NotifierSettings":
        """Sans bloc email dans le YAML, le .env suffit : BREVO_SMTP_LOGIN, BREVO_SMTP_KEY, SUPEXT_MAIL_FROM."""
        login, key, sender = (os.environ.get(k, "").strip() for k in ("BREVO_SMTP_LOGIN", "BREVO_SMTP_KEY", "SUPEXT_MAIL_FROM"))
        if self.email is None and login and key and sender:
            self.email = EmailSettings(provider="brevo", username=login, password=key, sender=sender,
                                       sender_name=os.environ.get("SUPEXT_MAIL_FROM_NAME", "Supext").strip() or None)
        return self


class EdgeSettings(BaseModel):
    database: str = "sqlite:///data/supext.db"
    # Historique des KPI : fichier SQLite local de taille fixe. Vide = à côté de la base principale.
    history_database: str | None = None
    public_url: str = "http://localhost:8000"
    ingest_tokens: dict[str, str]  # core_id -> jeton
    heartbeat_timeout: float = 300  # secondes sans nouvelles d'un Core avant alerte
    evaluate_interval: float = 30
    purge_after_days: float = 30  # contrôles plus remontés depuis ce délai : supprimés
    ui_users: dict[str, str] = Field(default_factory=dict)  # vide = pas d'authentification (dev uniquement)
    # Module Paramètres : mot de passe haché (python -m supext.edge hash-password). Vide = module fermé.
    admin_password_hash: str | None = None
    secret_key: str | None = None  # signe le cookie de session ; aléatoire à chaque démarrage si vide
    notifiers: NotifierSettings = Field(default_factory=NotifierSettings)
    contacts: list[Contact] = Field(default_factory=list)
    groups: dict[str, Group] = Field(default_factory=dict)
    rules: list[Rule] = Field(default_factory=list)
    reperes: list[Repere] = Field(default_factory=lambda: list(REPERES_PAR_DEFAUT))

    @model_validator(mode="after")
    def _check_references(self) -> "EdgeSettings":
        contact_ids = {c.id for c in self.contacts}
        for gname, group in self.groups.items():
            for m in group.members:
                if m not in contact_ids:
                    raise ValueError(f"Groupe {gname!r} : contact inconnu {m!r}")
        for rule in self.rules:
            for step in rule.steps:
                for g in step.groups:
                    if g not in self.groups:
                        raise ValueError(f"Règle {rule.name!r} : groupe inconnu {g!r}")
        return self

    def contact(self, contact_id: str) -> Contact:
        return next(c for c in self.contacts if c.id == contact_id)


def load_settings(path: str) -> EdgeSettings:
    data: dict[str, Any] = load_yaml(path)
    return EdgeSettings.model_validate(data)
