from __future__ import annotations

from pathlib import Path

from harness.knowledge.skills_registry import _DocumentRegistry

DEFAULT_BUNDLED_CONNECTORS_DIR = Path(__file__).resolve().parents[1] / "connectors"


class ConnectorsRegistry(_DocumentRegistry):
    """On-demand registry for bundled and custom connector documentation."""

    item_label = "Connector"
    doc_filename = "CONNECTOR.md"
    meta_filename = "connector.yaml"
    custom_rel_dir = "workspace/custom-connectors"

    def __init__(
        self,
        home_dir: Path | str | None = None,
        *,
        bundled_dir: Path | str | None = DEFAULT_BUNDLED_CONNECTORS_DIR,
        custom_dir: Path | str | None = None,
    ):
        super().__init__(home_dir, bundled_dir=bundled_dir, custom_dir=custom_dir)
