"""Build allowlisted, portable desktop packages from the standalone skill."""

import json
import shutil
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "2.0.0"
NAME = "verify-review"
MARKET = "verify-review-local"
DESCRIPTION = (
    "Review Git changes in a separate agent session with explicit file coverage."
)
SHARED = ("scripts/verify.py", "scripts/manifest-patterns.txt")


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def bundle(output):
    output.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        stage = Path(temp)
        market = stage / "desktop"
        plugin = market / "plugins" / NAME
        skill = plugin / "skills/desktop-review"
        skill.mkdir(parents=True)
        for src, dst in (
            ("desktop/SKILL.md", "SKILL.md"),
            ("SKILL.md", "WORKFLOW.md"),
            ("README.md", "README.md"),
            ("config.example.toml", "config.example.toml"),
            *((path, path) for path in SHARED),
        ):
            (skill / dst).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / src, skill / dst)
        info = {"name": NAME, "version": VERSION, "description": DESCRIPTION}
        shutil.copyfile(ROOT / "README.md", plugin / "README.md")
        write(plugin / "plugin.json", info)
        write(plugin / ".codex-plugin/plugin.json", dict(info, skills="./skills/"))
        write(
            plugin / ".claude-plugin/plugin.json",
            dict(info, author={"name": "Verify Review"}),
        )
        path = "./plugins/" + NAME
        write(
            market / ".agents/plugins/marketplace.json",
            {
                "name": MARKET,
                "plugins": [
                    {
                        "name": NAME,
                        "source": {"source": "local", "path": path},
                        "policy": {
                            "installation": "AVAILABLE",
                            "authentication": "ON_INSTALL",
                        },
                        "category": "Productivity",
                    }
                ],
            },
        )
        write(
            market / ".claude-plugin/marketplace.json",
            {
                "name": MARKET,
                "owner": {"name": "Verify Review"},
                "description": DESCRIPTION,
                "plugins": [dict(info, source=path)],
            },
        )
        with zipfile.ZipFile(
            stage / "verify-review-desktop.zip", "w", zipfile.ZIP_DEFLATED
        ) as z:
            for file in sorted(market.rglob("*")):
                if file.is_file():
                    z.write(file, file.relative_to(market).as_posix())
        with zipfile.ZipFile(
            stage / "verify-review.mcpb", "w", zipfile.ZIP_DEFLATED
        ) as z:
            z.write(ROOT / "desktop/manifest.json", "manifest.json")
            z.write(ROOT / "desktop/server.py", "scripts/server.py")
            for src in SHARED:
                z.write(ROOT / src, src)
        target = output / "desktop"
        if target.exists():
            if (
                target.is_symlink()
                or not (target / ".agents/plugins/marketplace.json").is_file()
            ):
                raise ValueError(f"Unrecognized build directory {target}")
            target.rename(stage / "previous")
        market.rename(target)
        for name in ("verify-review-desktop.zip", "verify-review.mcpb"):
            (stage / name).replace(output / name)


if __name__ == "__main__":
    bundle(ROOT / "build")
