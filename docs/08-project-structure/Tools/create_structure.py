#!/usr/bin/env python3
# Author: planning scaffold (draft); run: py -3.12 create_structure.py --root .
# Only creates directories and empty package markers. No dependencies required.
import argparse
from pathlib import Path
DIRS = ['assets', 'client', 'common', 'data', 'database', 'docs', 'experiments', 'server', 'tests', 'tools', 'assets/branding', 'assets/icons', 'assets/vehicles', 'client/features', 'client/network', 'client/state', 'client/ui', 'data/db', 'data/logs', 'data/temp', 'data/texts', 'database/postgresql', 'database/seed', 'database/sqlite', 'docs/01-requirements', 'docs/02-use-cases', 'docs/03-protocol', 'docs/04-architecture', 'docs/05-database', 'docs/06-workflows', 'docs/07-ui-ux', 'docs/08-project-structure', 'experiments/results', 'server/application', 'server/business', 'server/infrastructure', 'server/network', 'server/persistence', 'server/repositories', 'tests/fixtures', 'tests/helpers', 'tests/integration', 'tests/unit', 'client/features/admin', 'client/features/auth', 'client/features/chat', 'client/features/connection', 'client/features/lobby', 'client/features/practice', 'client/features/profile', 'client/features/race', 'client/features/ranking', 'client/features/room', 'client/ui/components', 'database/seed/texts', 'server/business/admin', 'server/business/auth', 'server/business/chat', 'server/business/lobby', 'server/business/player', 'server/business/practice', 'server/business/race', 'server/business/ranking', 'server/business/room']
PACKAGES = ['client', 'client/features', 'client/features/admin', 'client/features/auth', 'client/features/chat', 'client/features/connection', 'client/features/lobby', 'client/features/practice', 'client/features/profile', 'client/features/race', 'client/features/ranking', 'client/features/room', 'client/network', 'client/state', 'client/ui', 'client/ui/components', 'common', 'experiments', 'server', 'server/application', 'server/business', 'server/business/admin', 'server/business/auth', 'server/business/chat', 'server/business/lobby', 'server/business/player', 'server/business/practice', 'server/business/race', 'server/business/ranking', 'server/business/room', 'server/infrastructure', 'server/network', 'server/persistence', 'server/repositories', 'tests', 'tests/helpers', 'tests/integration', 'tests/unit', 'tools']

def main():
    p = argparse.ArgumentParser(description="Preview/create LTM15 directory scaffold; never overwrite files")
    p.add_argument("--root", type=Path, default=Path.cwd())
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    root = a.root.resolve(strict=True)
    if root.name.casefold() != "ltm15-viettype-race" or not (root / ".git").exists():
        p.error("Expected existing ltm15-viettype-race Git checkout")
    targets = [(root / d, True) for d in DIRS] + [(root / d / "__init__.py", False) for d in PACKAGES]
    # Preflight all targets, reject linked paths or wrong file types before applying.
    for path, is_dir in targets:
        for parent in [path, *path.parents]:
            if parent == root: break
            if parent.is_symlink() or (hasattr(parent, "is_junction") and parent.is_junction()):
                p.error(f"Linked path rejected: {parent}")
        if path.exists() and (not path.is_dir() if is_dir else not path.is_file()):
            p.error(f"Path type conflict: {path}")
    created = 0
    for path, is_dir in targets:
        if path.exists():
            print("KEEP", path.relative_to(root)); continue
        print("CREATE" if a.apply else "WOULD CREATE", path.relative_to(root))
        if a.apply:
            if is_dir: path.mkdir(parents=True, exist_ok=True)
            else:
                try:
                    with path.open("x", encoding="utf-8"): pass
                except FileExistsError:
                    continue
        created += 1
    print(f"{'Created' if a.apply else 'Planned'}: {created}. No application modules written.")
if __name__ == "__main__": main()
