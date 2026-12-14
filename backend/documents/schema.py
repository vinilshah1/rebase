from typing import Any

from drf_spectacular.generators import SchemaGenerator

from .serializers import RequestBody


def require_workspace_request_objects(
    result: dict[str, Any], generator: SchemaGenerator, **kwargs: object
) -> dict[str, Any]:
    """Document the nonempty, closed JSON objects enforced by RequestBody."""
    schemas = result.get("components", {}).get("schemas", {})
    for path in result["paths"].values():
        for operation in path.values():
            body = operation.get("requestBody", {})
            content = body.get("content", {}).get("application/json", {})
            reference = content.get("schema", {}).get("$ref", "")
            component_name = reference.removeprefix("#/components/schemas/")
            if component_name not in schemas:
                continue
            component = generator.registry[component_name, "schemas"]
            if not isinstance(component.object, RequestBody):  # pyright: ignore[reportUnknownMemberType]
                continue
            body["required"] = True
            schemas[component_name].update(additionalProperties=False, minProperties=1)
    return result
