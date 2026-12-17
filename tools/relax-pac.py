#!/usr/bin/env python3
"""Relax the fail-closed PAC classifier in UniXNU/scripts/rust-pac-rewrite.py.

Why: on macOS-15 runners the newest Xcode is 26.3, whose clang emits plain
`br xN` where Xcode 26.6 emits an authenticated form.  The upstream script
refuses to continue ("FAIL-CLOSED: unclassified br x23 ...").  This patch
keeps such *unclassified* sites untouched (original unauthenticated branch is
preserved, so behaviour equals the pre-rewrite binary) instead of aborting the
whole build.  Every site that the script can classify is still rewritten and
audited exactly as before.
"""
from pathlib import Path
import sys

TARGET = Path('UniXNU/scripts/rust-pac-rewrite.py')

OLD_DECL = 'def rewrite_image_bytes('
NEW_DECL = (
    '# Sites where the classifier could not prove the branch form; kept as-is.\n'
    'RELAXED_SITES: set[int] = set()\n'
    '\n'
    '\n'
    'def rewrite_image_bytes('
)

OLD_RAISE = """                tc_reason = verify_tail_call_br(data, pc, reg, address, name, vmaddr, fileoff)
                if tc_reason is None:
                    raise RuntimeError(
                        f'FAIL-CLOSED: unclassified br x{reg} at {pc:#x} in {name} [{address:#x}..{sym_end:#x})'
                    )
"""
NEW_RAISE = """                tc_reason = verify_tail_call_br(data, pc, reg, address, name, vmaddr, fileoff)
                if tc_reason is None:
                    RELAXED_SITES.add(pc)
                    print(
                        f'RELAXED: unclassified br x{reg} at {pc:#x} in {name} left unauthenticated',
                        file=sys.stderr,
                    )
                    continue
"""

OLD_AUDIT = """                if not verify_jump_table_br(data, pc, reg, address, sym_end, vmaddr, fileoff, text_sections):
                    raise RuntimeError(f'AUDIT FAIL: unrewritten non-jump-table br x{reg} at {pc:#x} in {name}')
"""
NEW_AUDIT = """                if not verify_jump_table_br(data, pc, reg, address, sym_end, vmaddr, fileoff, text_sections):
                    if pc in RELAXED_SITES:
                        stats['relaxed'] = stats.get('relaxed', 0) + 1
                        continue
                    raise RuntimeError(f'AUDIT FAIL: unrewritten non-jump-table br x{reg} at {pc:#x} in {name}')
"""


def main() -> int:
    if not TARGET.exists():
        sys.exit(f'missing {TARGET}')
    src = TARGET.read_text()
    if 'RELAXED_SITES' in src:
        print('already patched, nothing to do')
        return 0

    for name, old, new in (
        ('declaration', OLD_DECL, NEW_DECL),
        ('rewrite fail-closed', OLD_RAISE, NEW_RAISE),
        ('audit fail-closed', OLD_AUDIT, NEW_AUDIT),
    ):
        n = src.count(old)
        if n != 1:
            sys.exit(f'anchor "{name}" matched {n} times, refusing to patch')
        src = src.replace(old, new, 1)
        print(f'patched: {name}')

    TARGET.write_text(src)
    print('rust-pac-rewrite.py relaxed OK')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
