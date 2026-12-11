from typing import Any

from resilient_logger.utils import get_user_value, parse_uuid


def cityinfra_resolve_actor(actor: Any) -> dict[str, Any]:
    """Build the actor of an audit log entry for resilient-logger, identified by ids only.

    The email is left out: the user's helusers UUID and the city-infrastructure-platform primary key are enough to
    look the user up. The email key stays, with no value, so that the document keeps its shape.

    Args:
        actor (Any): The user, a dict describing the actor, or None.

    Returns:
        dict[str, Any]: The actor's uuid, its version, email (always None) and cityinfra_pk.
    """
    actor_uuid = parse_uuid(get_user_value(actor, "uuid"))
    return {
        "uuid": str(actor_uuid) if actor_uuid else None,
        "version": actor_uuid.version if actor_uuid else None,
        "email": None,
        "cityinfra_pk": parse_uuid(get_user_value(actor, "pk")),
    }
