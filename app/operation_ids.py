"""One operationId per operation in the OpenAPI schema (ops FIX-OPENAPI-OPERATIONID-1223).

FastAPI builds the operationId per route, "<name>_<path>_<method>", and takes the method
from ``list(route.methods)[0]``. A route for GET and HEAD so gives both operations the same
operationId, and because ``methods`` is a set, the ending changes with the hash seed of the
process. OpenAPI wants the value unique; client generators name their functions after it.

``generate_unique_id_function`` cannot help: it is called once per route too.
"""


def per_method(schema: dict) -> dict:
    """Give operations of one path that share an operationId their own method as ending.

    Changes ``schema`` in place and returns it. A second call finds nothing to do, so it
    can run on the schema FastAPI caches. An operationId that two paths share is left as
    it is: that is a mistake in the routes, and c-openapi-refs-resolve reports it.
    """
    for item in (schema.get("paths") or {}).values():
        shared: dict = {}
        for method, op in item.items():
            if isinstance(op, dict) and op.get("operationId"):
                shared.setdefault(op["operationId"], []).append(method)
        for op_id, methods in shared.items():
            if len(methods) < 2:
                continue
            stem, _, ending = op_id.rpartition("_")
            if ending not in methods:
                stem = op_id
            for method in methods:
                item[method]["operationId"] = f"{stem}_{method}"
    return schema
