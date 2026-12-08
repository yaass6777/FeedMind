"""Repository layer: database queries and persistence only.

Repositories receive a ``Session`` from their caller and perform database
operations (select, add, flush, delete). They never call ``commit()`` or
``rollback()``: the service layer owns the transaction (see ``app.services``).
"""
