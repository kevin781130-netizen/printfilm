"""Public status for one exact model and workflow. Never authorizes dispatch."""


def visible_state(online, compatibility, context, result):
    if not online or compatibility != "COMPATIBLE" or not context:
        return "UNKNOWN"
    if not all((context.runtime_identity, context.artifact_fp, context.workflow_key, context.workflow_sha)):
        return "UNKNOWN"
    return result.get("state") or "UNKNOWN"
