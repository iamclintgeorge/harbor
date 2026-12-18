from __future__ import annotations

from harbor.agent.host import Host
from harbor.core.errors import Conflict, Invalid
from harbor.core.settings import BudgetSettings

MINIMUM_RESERVE_MB = 5632
RESERVE_FRACTION = 0.4
MINIMUM_HARBOR_MB = 1024
MINIMUM_APP_MB = 64
# (largest RAM in MB, label, default memory per app). Labels only; the reserve formula decides the budget.
TIERS = ((8 * 1024, "Small", 512), (16 * 1024, "Medium", 1024), (None, "Large", 2048))


class ResourceBudget:
    """How much memory and CPU Harbor apps may use, keeping a reserve for Frappe, MariaDB and Redis."""

    def __init__(self, host: Host, settings: BudgetSettings):
        self.host = host
        self.settings = settings

    @property
    def total_mb(self) -> int:
        return self.host.total_memory_mb

    @property
    def reserve_mb(self) -> int:
        if self.settings.reserve_mb is not None:
            return self.settings.reserve_mb
        return max(MINIMUM_RESERVE_MB, int(self.total_mb * RESERVE_FRACTION))

    @property
    def harbor_mb(self) -> int:
        if self.settings.harbor_mb is not None:
            return self.settings.harbor_mb
        return max(MINIMUM_HARBOR_MB, self.total_mb - self.reserve_mb)

    @property
    def tier(self) -> tuple[str, int]:
        return next((label, memory) for limit, label, memory in TIERS if limit is None or self.total_mb <= limit)

    @property
    def default_app_mb(self) -> int:
        return self.settings.default_app_mb or self.tier[1]

    @property
    def harbor_cpus(self) -> float:
        return max(1.0, self.host.cpu_count - self.settings.reserve_cpus)

    def check(self, memory_mb: int, cpus: float, allocated_mb: int) -> None:
        """Refuse limits that are out of range or would push Harbor past its memory budget."""
        if memory_mb < MINIMUM_APP_MB:
            raise Invalid("invalid_limits", f"Give the app at least {MINIMUM_APP_MB} MB of memory.")
        if not 0.1 <= cpus <= self.harbor_cpus:
            raise Invalid("invalid_limits", f"CPU limit must be between 0.1 and {self.harbor_cpus:g}.")
        free_mb = self.harbor_mb - allocated_mb
        if free_mb < 0:
            raise Conflict(
                "over_budget",
                f"Apps already have {allocated_mb} MB but Harbor's budget is {self.harbor_mb} MB on this server. "
                "Stop or shrink apps before adding more.",
            )
        if memory_mb > free_mb:
            raise Conflict(
                "budget_exceeded",
                f"The app asks for {memory_mb} MB but only {max(free_mb, 0)} MB of Harbor's budget is free.",
            )

    def to_dict(self, allocated_mb: int, used_mb: int | None = None) -> dict:
        return {
            "used_mb": used_mb,
            "available_mb": self.host.available_memory_mb,
            "total_mb": self.total_mb,
            "reserve_mb": self.reserve_mb,
            "harbor_mb": self.harbor_mb,
            "harbor_cpus": self.harbor_cpus,
            "allocated_mb": allocated_mb,
            "free_mb": max(self.harbor_mb - allocated_mb, 0),
            # The host shrank (a smaller box or a VM resize): running apps keep running, new ones are refused.
            "over_budget": allocated_mb > self.harbor_mb,
            "tier": self.tier[0],
            "default_app_mb": self.default_app_mb,
            "default_app_cpus": self.settings.default_app_cpus,
        }
