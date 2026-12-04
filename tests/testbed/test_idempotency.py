"""Write idempotency (I3): same key twice -> one side effect, second result replayed."""

from roc.mockenv.registry import call_tool
from roc.mockenv.world import World


def test_same_key_twice_yields_one_side_effect(rich_world: World) -> None:
    args = {"service": "settle-conn-pool"}
    first = call_tool(rich_world, "restart_service", args, idempotency_key="dup-key")
    second = call_tool(rich_world, "restart_service", args, idempotency_key="dup-key")

    assert first["replayed"] is False
    assert second["replayed"] is True
    assert first["status_after"] == second["status_after"]

    count = rich_world.conn.execute(
        "SELECT COUNT(*) FROM side_effects WHERE idempotency_key = ?", ("dup-key",)
    ).fetchone()[0]
    assert count == 1


def test_replay_does_not_reapply_the_effect(rich_world: World) -> None:
    args = {"db": "settledb", "pid": 999}
    call_tool(rich_world, "kill_db_session", args, idempotency_key="kill-1")
    sessions_after_first = rich_world.list_db_sessions("settledb")
    assert len(sessions_after_first) == 1  # 999 killed, 1000 remains

    call_tool(rich_world, "kill_db_session", args, idempotency_key="kill-1")
    sessions_after_replay = rich_world.list_db_sessions("settledb")
    assert sessions_after_replay == sessions_after_first


def test_different_keys_apply_independently(rich_world: World) -> None:
    out1, replayed1 = rich_world.apply_write(
        "k-a", "purge_temp_files", {}, lambda: rich_world.purge_temp_files("batch-01", "/batch/tmp")
    )
    out2, replayed2 = rich_world.apply_write(
        "k-b", "purge_temp_files", {}, lambda: rich_world.purge_temp_files("batch-01", "/batch/tmp")
    )
    assert replayed1 is False
    assert replayed2 is False
    count = rich_world.conn.execute("SELECT COUNT(*) FROM side_effects").fetchone()[0]
    assert count == 2
