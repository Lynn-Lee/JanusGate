"""Read all ticket references for one tenant in a bounded number of queries."""

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.workflows.service_models import WorkflowRequestRecord
from app.models.account import Account
from app.models.asset import Asset
from app.models.user import User


async def describe(db: AsyncSession, records: list[WorkflowRequestRecord]) -> None:
    if not records:
        return
    tenant = records[0].tenant_id
    assets = {r.asset_id for r in records}
    people = {uid for r in records for uid in (r.requester_id, r.approver_id)}
    people.update(uid for r in records for s in r.steps for uid in s.approver_user_ids)
    users = {
        str(uid): display or username
        for uid, display, username in await db.execute(
            select(User.id, User.display_name, User.username).where(
                User.tenant_id == tenant, cast(User.id, String).in_(people)
            )
        )
    }
    targets = {
        str(aid): (name, address)
        for aid, name, address in await db.execute(
            select(Asset.id, Asset.name, Asset.address).where(
                Asset.tenant_id == tenant, cast(Asset.id, String).in_(assets)
            )
        )
    }
    accounts = {
        (str(asset), str(aid), protocol): username
        for asset, aid, protocol, username in await db.execute(
            select(Account.asset_id, Account.id, Account.protocol, Account.username).where(
                Account.tenant_id == tenant,
                cast(Account.asset_id, String).in_(assets),
                cast(Account.id, String).in_({r.account_id for r in records}),
            )
        )
    }
    for row in records:
        row.asset_name, row.asset_address = targets.get(row.asset_id, ("", ""))
        row.target_account_name = accounts.get(
            (row.asset_id, row.account_id, row.protocol), row.account_id
        )
        row.requester_name = users.get(row.requester_id, row.requester_username or row.requester_id)
        row.approver_name = users.get(row.approver_id, row.approver_username)
        for item in row.steps:
            item.approver_usernames = [users.get(uid, uid) for uid in item.approver_user_ids]
        row.approver_names = [name for s in row.steps for name in s.approver_usernames] or (
            [row.approver_name] if row.approver_name else []
        )
