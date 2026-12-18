"""Turn locale/*/LC_MESSAGES/django.po into django.mo (what Django reads).

Pure Python, so it works on Windows without installing GNU gettext.
Run it after editing a translation in django.po:   py compile_translations.py
Then commit both the .po and the .mo files.
"""
import ast
import struct
from pathlib import Path

BASE = Path(__file__).resolve().parent


def read_po(path):
    """msgid -> msgstr. A plural entry is stored the way .mo files want it:
    'singular\\0plural' -> 'form0\\0form1'."""
    entries = {}
    msgid = plural = None
    forms, section = {}, None

    def flush():
        if msgid is None:
            return
        if plural is not None:
            if forms and all(forms.values()):
                entries[msgid + '\0' + plural] = '\0'.join(forms[i] for i in sorted(forms))
        elif forms.get(0):
            entries[msgid] = forms[0]
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('msgid '):
            flush()
            msgid, plural, forms, section = ast.literal_eval(line[6:]), None, {}, 'id'
        elif line.startswith('msgid_plural '):
            plural, section = ast.literal_eval(line[13:]), 'plural'
        elif line.startswith('msgstr['):
            n = int(line[7:line.index(']')])
            forms[n], section = ast.literal_eval(line[line.index(']') + 1:].strip()), n
        elif line.startswith('msgstr '):
            forms[0], section = ast.literal_eval(line[7:]), 0
        elif line.startswith('"'):
            if section == 'id':
                msgid += ast.literal_eval(line)
            elif section == 'plural':
                plural += ast.literal_eval(line)
            else:
                forms[section] += ast.literal_eval(line)
    flush()
    return entries


def write_mo(entries, path):
    keys = sorted(entries)
    ids = b''.join(k.encode('utf-8') + b'\0' for k in keys)
    strs = b''.join(entries[k].encode('utf-8') + b'\0' for k in keys)
    n = len(keys)
    key_start = 7 * 4 + 16 * n
    val_start = key_start + len(ids)
    koffsets, voffsets, ko, vo = [], [], 0, 0
    for k in keys:
        kb, vb = k.encode('utf-8'), entries[k].encode('utf-8')
        koffsets += [len(kb), key_start + ko]
        voffsets += [len(vb), val_start + vo]
        ko += len(kb) + 1
        vo += len(vb) + 1
    header = struct.pack('Iiiiiii', 0x950412de, 0, n, 7 * 4, 7 * 4 + 8 * n, 0, 0)
    path.write_bytes(header + struct.pack(f'{2 * n}i', *koffsets) + struct.pack(f'{2 * n}i', *voffsets) + ids + strs)


if __name__ == '__main__':
    for po in BASE.glob('locale/*/LC_MESSAGES/*.po'):
        entries = read_po(po)
        write_mo(entries, po.with_suffix('.mo'))
        print(f'{po.relative_to(BASE)}: {len(entries) - ("" in entries)} translations compiled')
