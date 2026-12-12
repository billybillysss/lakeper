"""Grant permissions when run. Importing never authenticates or sends requests."""

import json
import os

from lakeper import Endpoints, Lakeper


def main() -> None:
    client = Lakeper(
        os.environ["FABRIC_WORKSPACE_ID"],
        endpoints=Endpoints(metadata=os.getenv("FABRIC_METADATA_ORIGIN")),
    )
    lakehouse = client.lakehouse(os.environ["FABRIC_LAKEHOUSE_ID"])
    principal = client.principals.service_principal(
        object_id=os.environ["FABRIC_PRINCIPAL_OBJECT_ID"]
    )
    # This changes direct permissions. Run only in an approved test workspace.
    result = lakehouse.grant(
        principal,
        permissions=["Read", "Execute"],
        mode="add",
    )
    print(json.dumps(result.to_dict(), indent=2))

    # Graph lookup is enabled by default. To resolve an application/client ID:
    # principal = client.principals.service_principal(client_id="APPLICATION_UUID")
    #
    # To remove direct Lakehouse and SQL assignments instead:
    # result = lakehouse.revoke(principal)
    #
    # Optional: client.close() or `with Lakeper(...) as client` for prompt cleanup.


if __name__ == "__main__":
    main()
