"""Maintenance configuration, read from ``TASKRAIL_*`` environment variables."""

from pydantic import Field

from taskrail_core.settings import InputSettings


class MaintenanceSettings(InputSettings):
    reaper_interval_seconds: float = Field(default=5.0, gt=0, le=3600)
    reaper_batch_size: int = Field(default=100, ge=1, le=1000)
    scheduler_interval_seconds: float = Field(default=1.0, gt=0, le=3600)
    scheduler_batch_size: int = Field(default=100, ge=1, le=1000)
    reconciler_interval_seconds: float = Field(default=1.0, gt=0, le=3600)
    reconciler_batch_size: int = Field(default=100, ge=1, le=1000)
    # How often the totals for monitoring are counted. This reads every job, so a long history
    # calls for a longer interval. Nothing is counted without TASKRAIL_METRICS_PORT.
    snapshot_interval_seconds: float = Field(default=15.0, ge=1, le=3600)

    @property
    def longest_interval_seconds(self) -> float:
        return max(
            self.reaper_interval_seconds,
            self.scheduler_interval_seconds,
            self.reconciler_interval_seconds,
            self.snapshot_interval_seconds,
        )
