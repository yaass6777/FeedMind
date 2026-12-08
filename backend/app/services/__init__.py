"""Service layer: business logic and orchestration.

Transaction ownership (architectural rule):

- **Services own transactions.** A service method is the unit of work: it calls
  ``session.commit()`` when the operation succeeds and ``session.rollback()`` when
  it fails, so a multi-step operation is committed (or undone) as a whole.
- **Repositories** (``app.repositories``) only run queries and add/flush/delete
  rows on the session they are given. They never commit or roll back.
- **API routes and dependencies** never commit or roll back; they call a service.
  Read-only dependencies such as ``get_current_user`` only query.
- ``get_db`` only provides and closes the session; closing discards anything left
  uncommitted. There is no Unit of Work framework: the session itself is the unit.
"""
