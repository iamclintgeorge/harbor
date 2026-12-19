from __future__ import annotations

from harbor.agent.host import Host
from harbor.core.errors import Conflict, Invalid
from harbor.core.settings import BudgetSettings

MINIMUM_RESERVE_MB = 5632
RESERVE_FRACTION = 0.4
MINIMUM_HARBOR_MB = 1024
MINIMUM_APP_MB = 64
# Apps may be given more than Harbor's total, because few use their limit at the same time. New ones
# are refused only when the memory really in use gets this close to the total.
FULL_FRACTION = 0.85
# How much of its memory an app, and Harbor as a whole, may move to zram. Compressed memory still takes
# space from Frappe, and the kernel doesn't count it against Harbor.
SWAP_FRACTION = 0.25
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
        wanted = max(MINIMUM_RESERVE_MB, int(self.total_mb * RESERVE_FRACTION))
        # A 4 GB machine can't keep that much, and apps always get the minimum.
        return min(wanted, max(0, self.total_mb - MINIMUM_HARBOR_MB))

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

    @property
    def harbor_swap_mb(self) -> int:
        """Only for zram: swapping to a disk would slow Frappe's own disk work."""
        return get_swap_mb(self.harbor_mb) if self.host.has_zram else 0

    def is_full(self, used_mb: int | None) -> bool:
        return (used_mb or 0) >= self.harbor_mb * FULL_FRACTION

    def check(self, memory_mb: int, cpus: float, used_mb: int | None) -> None:
        """Refuse limits that are out of range, and any new app while the running ones fill Harbor's memory."""
        if memory_mb < MINIMUM_APP_MB:
            raise Invalid("invalid_limits", f"Give the app at least {MINIMUM_APP_MB} MB of memory.")
        if not 0.1 <= cpus <= self.harbor_cpus:
            raise Invalid("invalid_limits", f"CPU limit must be between 0.1 and {self.harbor_cpus:g}.")
        if memory_mb > self.harbor_mb:
            raise Conflict(
                "budget_exceeded",
                f"The app asks for {memory_mb} MB, but all apps together get {self.harbor_mb} MB on this server.",
            )
        if self.is_full(used_mb):
            raise Conflict(
                "memory_full",
                f"Apps are using {used_mb} MB of the {self.harbor_mb} MB they share. Stop one before adding more.",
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
            # Apps may ask for more than there is. If they all do at once, the kernel stops one of them.
            "overcommitted": allocated_mb > self.harbor_mb,
            "full": self.is_full(used_mb),
            "tier": self.tier[0],
            "default_app_mb": self.default_app_mb,
            "default_app_cpus": self.settings.default_app_cpus,
        }


def get_swap_mb(memory_mb: int) -> int:
    return int(memory_mb * SWAP_FRACTION)
