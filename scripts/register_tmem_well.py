#!/usr/bin/env python3
"""Source-checkout entry point for the installed well workflow."""

from tmem_align.audit_v1.commands import read_cyx
from tmem_align.well_workflows.registration import main as installed_main


def main(argv=None):
    from run_260213_longitudinal_pilot import register_stack

    return installed_main(argv, read_plane=read_cyx, register_stack=register_stack)


if __name__ == "__main__":
    main()
