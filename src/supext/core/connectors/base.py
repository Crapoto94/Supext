from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from supext.common.models import CheckResult


class Connector(ABC):
    """Un connecteur interroge un outil et renvoie des CheckResult normalisés.

    Configuration commune (YAML) :
      id        identifiant unique, devient le champ `source` des résultats
      type      nom du connecteur (type_name)
      interval  secondes entre deux collectes (défaut 60)
      timeout   secondes max pour une collecte (défaut 60)
      category  catégorie affichée par défaut
    """

    type_name: ClassVar[str]
    default_category: ClassVar[str] = "Divers"

    def __init__(self, conf: dict[str, Any]):
        self.conf = conf
        self.id: str = conf["id"]
        self.interval: float = float(conf.get("interval", 60))
        self.timeout: float = float(conf.get("timeout", 60))
        self.category: str = conf.get("category", self.default_category)

    @abstractmethod
    async def collect(self) -> list[CheckResult]:
        """Renvoie l'état courant complet de la source. Lève une exception en cas d'échec."""

    def result(self, key: str, name: str, **kwargs: Any) -> CheckResult:
        kwargs.setdefault("category", self.category)
        return CheckResult(source=self.id, key=key, name=name, **kwargs)
