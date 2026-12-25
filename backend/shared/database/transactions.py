"""Session-bound database facade for atomic administrative operations."""
from backend.shared.exceptions.app_exceptions import BadRequestException


class SessionCollection:
    def __init__(self, collection, session):
        self.collection, self.session = collection, session

    def __getattr__(self, name):
        method = getattr(self.collection, name)
        def call(*args, **kwargs):
            kwargs['session'] = self.session
            return method(*args, **kwargs)
        return call


class SessionDatabase:
    def __init__(self, db, session):
        self.db, self.session = db, session

    def __getitem__(self, name):
        return SessionCollection(self.db[name], self.session)


async def run_transaction(
    db, callback, *,
    unavailable_message="This operation requires MongoDB replica set rs0. No data was changed.",
):
    hello = await db.client.admin.command('hello')
    if not hello.get('setName'):
        raise BadRequestException(unavailable_message)
    async with db.client.start_session() as session:
        async def execute(active_session):
            return await callback(SessionDatabase(db, active_session))
        return await session.with_transaction(execute)
