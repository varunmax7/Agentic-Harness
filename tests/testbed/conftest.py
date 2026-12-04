"""Shared fixtures for the P2 testbed suite."""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from roc.mockenv.world import (
    CertificateInit,
    ChangeInit,
    DbSessionInit,
    FileInit,
    JobInit,
    LogSignalInit,
    LogsInit,
    QueueInit,
    ReconciliationInit,
    ReferenceDataInit,
    ServiceInit,
    World,
    WorldInit,
)

BUSINESS_DATE = date(2026, 12, 2)


def rich_world_init() -> WorldInit:
    """A world exercising every table/condition type, independent of any scenario file."""
    return WorldInit(
        sim_start="2026-12-03T02:00:00+05:30",
        jobs={
            "settlement_batch": JobInit(
                status="FAILED",
                exit_code=2,
                host="batch-01",
                duration_s=60,
                error="FileNotFoundError: landing/nse/obligation_20261202.csv",
                blockers=[
                    {
                        "type": "file_present",
                        "source": "nse",
                        "file_type": "obligation",
                        "business_date": "2026-12-02",
                    }
                ],
                on_success=[{"type": "recon_clean", "business_date": "2026-12-02"}],
            ),
            "clearing_recon": JobInit(status="NOT_RUN", host="batch-02", duration_s=30),
        },
        files=[
            FileInit(
                source="nse",
                file_type="obligation",
                business_date=BUSINESS_DATE,
                expected_by="01:30",
                arrives_at="02:15",
                size_bytes=100,
                expected_size=100,
                checksum_ok=True,
            ),
            FileInit(
                source="bse",
                file_type="trades",
                business_date=BUSINESS_DATE,
                expected_by="00:30",
                arrives_at="00:28",
                size_bytes=10,
                expected_size=100,
                checksum_ok=False,
                retransmit_delay_s=120,
            ),
        ],
        reconciliation={"2026-12-02": ReconciliationInit(unsettled_count=100, breaks=0)},
        metrics={"batch-01": {"disk_used_pct": 95, "mem_used_pct": 50}},
        logs={
            "settlement_batch": LogsInit(
                noise_lines=310,
                seed=7,
                signals=[
                    LogSignalInit(
                        pos=0.9,
                        level="ERROR",
                        logger="settle.loader",
                        msg="FileNotFoundError: landing/nse/obligation_20261202.csv",
                    )
                ],
            )
        },
        services={"settle-conn-pool": ServiceInit(status="wedged", pool_in_use=50, pool_max=50)},
        db_sessions=[
            DbSessionInit(
                db="settledb",
                pid=999,
                user="report_ro",
                state="idle in transaction",
                duration_s=3000,
                blocking=True,
                waiting_on=None,
                query="SELECT 1",
            ),
            DbSessionInit(
                db="settledb",
                pid=1000,
                user="batch_svc",
                state="active",
                duration_s=10,
                blocking=False,
                waiting_on=999,
                query="UPDATE x",
            ),
        ],
        queues={
            "trade-events": QueueInit(lag=100, head_message_id="m-1", head_failures=10, dlq_depth=0)
        },
        certificates={
            "sftp.nse-sim": CertificateInit(
                subject="CN=test", not_after="2026-12-01T00:00:00+05:30"
            )
        },
        reference_data={"fx_rates": ReferenceDataInit(as_of="2026-12-01", rows=10)},
        changes=[
            ChangeInit(
                change_id="CHG-1",
                ts="2026-12-02T23:00:00+05:30",
                service="settlement",
                summary="test change",
                author="tester",
                rolled_back=False,
            )
        ],
    )


@pytest.fixture
def rich_world(tmp_path: Path) -> World:
    scenario = SimpleNamespace(world=rich_world_init(), id="TEST")
    return World.create(tmp_path / "run1", scenario, business_date=BUSINESS_DATE)
