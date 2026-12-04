"""The 2 NOTIFY tools (§9.3.4). No world-state effect; produce an identifier for the audit trail."""

from pydantic import BaseModel, ConfigDict

from roc.domain.ids import sha256_hex
from roc.mockenv.world import World


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Result(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PageOncallArgs(_Args):
    severity: str
    summary: str
    incident_id: str


class PageOncallResult(_Result):
    page_id: str


def page_oncall(world: World, args: PageOncallArgs) -> PageOncallResult:
    page_id = f"page-{sha256_hex(f'{args.incident_id}|{world.clock.now().isoformat()}')[:12]}"
    return PageOncallResult(page_id=page_id)


class PostStatusUpdateArgs(_Args):
    channel: str
    text: str
    incident_id: str


class PostStatusUpdateResult(_Result):
    message_id: str


def post_status_update(world: World, args: PostStatusUpdateArgs) -> PostStatusUpdateResult:
    key = f"{args.incident_id}|{args.channel}|{world.clock.now().isoformat()}"
    message_id = f"msg-{sha256_hex(key)[:12]}"
    return PostStatusUpdateResult(message_id=message_id)
