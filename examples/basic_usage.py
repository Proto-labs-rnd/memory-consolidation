#!/usr/bin/env python3
"""Example: analyze a workspace and print results.

Usage:
    python basic_usage.py /path/to/workspace
"""

from memory_consolidate.cli import main
import sys

workspace = sys.argv[1] if len(sys.argv) > 1 else "."

# Dry-run analysis with diff against existing MEMORY.md
print("=== Analysis (dry-run) ===")
main(["--workspace", workspace, "analyze", "--diff"])

# To apply (write to MEMORY.md) — uncomment:
# main(["--workspace", workspace, "apply"])

# To list available backups:
# main(["--workspace", workspace, "list-backups"])

# To rollback from latest backup:
# main(["--workspace", workspace, "rollback"])
