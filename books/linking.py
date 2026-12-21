"""Keep every book entry on the card of a client (income) or a supplier (expenses).

The book's "Αιτιολογία" is free text: 'ΙΣΧΥΣ ΑΕ', 'BLUE STAR FERRIES - DIAGORAS', 'COSMOTE 06/02/21-05/03/21'.
So an entry is matched in steps, and a wrong merge is avoided rather than a missed one (two cards can be
joined later with `merge`; one card can't be split):

1. clean the text: drop dates and periods, '(...)', and the vessel after ' - '
2. the same name as a card, or as one of its other names (NameAlias). Accents, case, punctuation, Greek or
   Latin look-alike letters and the legal form (ΑΕ, ΙΚΕ, LTD…) don't matter
3. exactly one card whose name starts with it, or that it starts with ('ΙΣΧΥΣ ΑΕ' -> 'ΙΣΧΥΣ ΑΕ ΕΜΠΟΡΙΚΗ…')
4. otherwise a new client/supplier with the cleaned name.
"""
import bisect
import datetime
import re
import time
import unicodedata

from django.db import transaction
from django.utils import timezone

from tracker.models import Customer, Supplier

from .models import EXPENSE, INCOME, Entry, NameAlias
from .parser import BRANCH_TOTAL_DOCUMENT

MODEL = {INCOME: Customer, EXPENSE: Supplier}
FIELD = {INCOME: 'customer', EXPENSE: 'supplier'}
KIND_OF = {Customer: INCOME, Supplier: EXPENSE}

LATIN_TO_GREEK = str.maketrans('ABEHIKMNOPTXYZ', 'ΑΒΕΗΙΚΜΝΟΡΤΧΥΖ')
LEGAL_FORMS = {'ΑΕ', 'ΝΑΕ', 'ΑΝΕ', 'ΝΕ', 'ΕΠΕ', 'ΙΚΕ', 'ΟΕ', 'ΕΕ', 'ΑΒΕΕ', 'ΑΕΒΕ', 'ΜΟΝ', 'ΜΟΝΟΠΡΟΣΩΠΗ',
               'ΜΟΝΟΠΡΟΣΩΠΟΣ', 'ΜΟΝΟΠ', 'ΜΟΝΟΠΡ', 'ΝΕΠΑ', 'ΜΕΠΕ', 'ΑΕΕ', 'ΑΕΤΒΕ', 'ΚΑΙ', 'ΣΙΑ',
               'LTD', 'LIMITED', 'SA', 'INC', 'PC', 'CO'}
LEGAL_FORMS = {w.translate(LATIN_TO_GREEK) for w in LEGAL_FORMS}
MIN_PREFIX = 5       # letters a name needs before it can match the start of a longer name
# Book lines that describe the expense instead of naming who was paid: no card for these
DESCRIPTIONS = ('ΕΝΟΙΚΙΟ', 'ΚΟΙΝΟΧΡΗΣΤΑ', 'ΑΠΟΣΒΕΣ', 'ΕΙΣΦΟΡΕΣ', 'ΕΞΟΔΑ', 'ΤΙΜΟΛΟΓΙΟ', 'ΑΓΟΡΕΣ', 'ΠΙΣΤΩΤΙΚΟ',
                'ΔΙΟΡΘΩΣΗ', 'ΜΙΣΘΟΙ', 'ΦΟΡΟΣ')


def _plain(text):
    s = unicodedata.normalize('NFD', str(text or ''))
    return ''.join(c for c in s if unicodedata.category(c) != 'Mn').upper()


def _words(name):
    words = [w.translate(LATIN_TO_GREEK) for w in re.split(r'[\W_]+', _plain(name).replace('.', '')) if w]
    return [w for w in words if w not in LEGAL_FORMS] or words


def name_key(name):
    """'Ισχύς Α.Ε.' -> 'ΙΣΧΥΣ': no accents, case, punctuation or legal form; Latin look-alikes as Greek."""
    return ''.join(_words(name))


DATE = r'\d{1,2}/\d{1,4}(?:/\d{2,4})?'


def is_description(text):
    return _plain(text).strip().startswith(DESCRIPTIONS)


def clean_name(text):
    """The company in a book line: 'COSMOTE (04/01/21-03/02/21)' -> 'COSMOTE',
    'BLUE STAR FERRIES - DIAGORAS' -> 'BLUE STAR FERRIES'."""
    s = re.sub(r'\([^)]*\)?', ' ', str(text or ''))
    s = re.sub(rf'{DATE}(?:\s*-\s*{DATE})?', ' ', s)
    s = re.split(r'\s+-\s+', s)[0]
    return ' '.join(s.split()).strip(' -,.:;')


class Matcher:
    """Finds the card for a name, among the clients or the suppliers."""

    def __init__(self, kind):
        self.kind, self.model, self.field = kind, MODEL[kind], FIELD[kind]
        self.keys = {}
        for pk, name in self.model.objects.order_by('id').values_list('id', 'name'):
            self.add(name, pk, overwrite=False)
        for key, pk in NameAlias.objects.filter(kind=kind).values_list('name_key', f'{self.field}_id'):
            if pk:
                self.keys.setdefault(key, pk)
        self.sorted = sorted(k for k in self.keys if len(k) >= MIN_PREFIX)

    def add(self, name, pk, overwrite=True):
        key = name_key(name)
        if key and (overwrite or key not in self.keys):
            if key not in self.keys and len(key) >= MIN_PREFIX and hasattr(self, 'sorted'):
                bisect.insort(self.sorted, key)
            self.keys[key] = pk

    def find(self, name):
        key = name_key(name)
        if len(key) < 2:
            return None
        if key in self.keys:
            return self.keys[key]
        if len(key) < MIN_PREFIX:
            return None
        hits = set()
        # cards whose name starts with this one: a run of the sorted list
        i = bisect.bisect_left(self.sorted, key)
        while i < len(self.sorted) and self.sorted[i].startswith(key):
            hits.add(self.keys[self.sorted[i]])
            i += 1
            if len(hits) > 1:
                return None
        # cards whose name is the start of this one
        for n in range(MIN_PREFIX, len(key)):
            if key[:n] in self.keys:
                hits.add(self.keys[key[:n]])
        return hits.pop() if len(hits) == 1 else None


def linkable(entries):
    return entries.exclude(counterparty='').exclude(document=BRANCH_TOTAL_DOCUMENT)


def link_entries(entries=None, create_missing=True):
    """Put entries without a client/supplier on one. Returns (linked, created)."""
    linked, created, _done = link_some(entries, create_missing)
    return linked, created


@transaction.atomic
def link_some(entries=None, create_missing=True, seconds=None):
    """Like link_entries, but stops after about `seconds` and returns (linked, created, done).
    Calling it again carries on: what is linked stays linked, new cards are already made."""
    started = time.monotonic()
    entries = linkable(entries if entries is not None else Entry.objects.all())
    linked = created = 0
    for kind in (INCOME, EXPENSE):
        matcher, field = Matcher(kind), FIELD[kind]
        pending = []                       # names of new cards; matcher holds them as -1, -2, …
        targets = []                       # (entry id, card id or -n for a pending one)
        for pk, text in entries.filter(kind=kind, **{f'{field}__isnull': True}).values_list('id', 'counterparty'):
            name = clean_name(text)
            if is_description(name):
                continue
            party_id = matcher.find(text) or matcher.find(name)
            if party_id is None:
                if not create_missing or len(name_key(name)) < 2:
                    continue
                pending.append(name)
                party_id = -len(pending)
                matcher.add(name, party_id)
            targets.append((pk, party_id))
        new_parties = _create_parties(matcher.model, [{'name': n} for n in pending])
        created += len(new_parties)
        by_party = {}
        for pk, pid in targets:
            by_party.setdefault(new_parties[-pid - 1].pk if pid < 0 else pid, []).append(pk)
        recent = timezone.localdate() - datetime.timedelta(days=365)
        for party_id, ids in by_party.items():
            linked += Entry.objects.filter(pk__in=ids).update(**{f'{field}_id': party_id})
            # a hidden (old) card that gets a new document is in use again: show it again
            if Entry.objects.filter(pk__in=ids, date__gte=recent).exists():
                matcher.model.objects.filter(pk=party_id, archived=True).update(archived=False)
            if seconds is not None and time.monotonic() - started > seconds:
                return linked, created, False
    return linked, created, True


def _create_parties(model, rows):
    """Create cards in bulk: rows are {'name': …, other fields}. Client names must be unique, so a taken
    client name gets ' (2)', ' (3)'…"""
    if not rows:
        return []
    taken = {n.lower() for n in model.objects.values_list('name', flat=True)} if model is Customer else set()
    objs = []
    for row in rows:
        name = row['name'].strip()[:250]
        if model is Customer and name.lower() in taken:
            n = 2
            while f'{name} ({n})'.lower() in taken:
                n += 1
            name = f'{name} ({n})'
        taken.add(name.lower())
        objs.append(model(**{**row, 'name': name}))
    return model.objects.bulk_create(objs, batch_size=500)


def _create_party(model, name, **fields):
    return _create_parties(model, [{'name': name, **fields}])[0]


# ---------------------------------------------------------------- client / supplier lists from SoftOne
LIST_TITLES = {'ΛΙΣΤΑΠΕΛΑΤΩΝ': INCOME, 'ΛΙΣΤΑΠΡΟΜΗΘΕΥΤΩΝ': EXPENSE}
LIST_COLUMNS = {   # header text, upper case without accents or punctuation -> field
    'ΕΠΩΝΥΜΙΑ': 'name', 'ΑΦΜ': 'tax_id', 'ΔΙΕΥΘΥΝΣΗ': 'address', 'ΠΕΡΙΟΧΗ': 'area', 'ΠΟΛΗ': 'city',
    'ΤΚ': 'postcode', 'ΤΗΛ1': 'phone', 'ΤΗΛ2': 'phone2', 'EMAIL': 'email',
}


def _cell(v):
    if v is None:
        return ''
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _label(v):
    return re.sub(r'[\W_]', '', _plain(_cell(v)))


def parse_party_list(rows):
    """A SoftOne 'Λίστα πελατών' / 'Λίστα προμηθευτών' export -> {'kind', 'rows': [{field: text}]}, else None."""
    kind = next((LIST_TITLES[_label(r[0])] for r in rows[:3] if r and _label(r[0]) in LIST_TITLES), None)
    if not kind:
        return None
    header_at = next((i for i, r in enumerate(rows[:15]) if r and _label(r[0]) == 'AA'), None)
    if header_at is None:
        return None
    columns = {i: LIST_COLUMNS.get(_label(h)) for i, h in enumerate(rows[header_at])}
    out = []
    for r in rows[header_at + 1:]:
        values = {f: _cell(r[i]) for i, f in columns.items() if f and i < len(r)}
        if values.get('name'):
            out.append(values)
    return {'kind': kind, 'rows': out}


def _digits(text):
    return re.sub(r'\D', '', text or '')


def plan_party_list(kind, rows):
    """Which cards the list rows would add or fill in. Matches by ΑΦΜ, then by name (never onto a card
    that has another ΑΦΜ). Rows of several lists of the same kind can be planned together."""
    model = MODEL[kind]
    matcher = Matcher(kind)
    tax_of = {pk: _digits(t) for pk, t in model.objects.values_list('id', 'tax_id') if len(_digits(t)) == 9}
    by_tax = {t: pk for pk, t in tax_of.items()}
    new, update, seen = [], [], set()
    for v in rows:
        tax = _digits(v.get('tax_id'))
        tax = tax if len(tax) == 9 else ''
        key = tax or name_key(v['name'])
        if key in seen:
            continue
        seen.add(key)
        pk = by_tax.get(tax) if tax else None
        if pk is None:
            pk = matcher.find(v['name'])
            if pk and tax and tax_of.get(pk, tax) != tax:
                pk = None              # same name, another ΑΦΜ: a different company
        if pk:
            update.append((pk, v))
        else:
            new.append(v)
    return {'kind': kind, 'new': new, 'update': update, 'n_rows': len(rows)}


def _party_fields(v):
    city = v.get('city') or v.get('area') or ''
    if v.get('postcode'):
        city = f"{city} {v['postcode']}".strip()
    phone = ', '.join(p for p in (v.get('phone'), v.get('phone2')) if p)
    email = re.search(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+', v.get('email', ''))
    fields = {'tax_id': _digits(v.get('tax_id'))[:20], 'address': v.get('address', '')[:255], 'city': city[:100],
              'phone': phone[:50], 'email': email.group(0) if email else ''}
    if len(fields['tax_id']) != 9:
        fields['tax_id'] = ''
    return {f: val for f, val in fields.items() if val}


@transaction.atomic
def apply_party_list(plan):
    """Add the new cards and fill in empty details (what is already filled in is never overwritten).
    The list's full name is kept as another name of the card, so book lines with it find the card."""
    kind, model, field = plan['kind'], MODEL[plan['kind']], FIELD[plan['kind']]
    created = len(_create_parties(model, [{'name': v['name'], **_party_fields(v)} for v in plan['new']]))
    parties = model.objects.in_bulk([pk for pk, _v in plan['update']])
    changed_parties, changed_fields, aliases = {}, set(), {}
    for pk, v in plan['update']:
        party = parties[pk]
        for f, val in _party_fields(v).items():
            if not getattr(party, f):
                setattr(party, f, val)
                changed_parties[pk] = party
                changed_fields.add(f)
        key = name_key(v['name'])[:255]
        if key and key != name_key(party.name):
            aliases.setdefault(key, NameAlias(kind=kind, name_key=key, name=v['name'][:255], **{field: party}))
    if changed_parties:
        model.objects.bulk_update(list(changed_parties.values()), sorted(changed_fields), batch_size=500)
    NameAlias.objects.bulk_create(list(aliases.values()), ignore_conflicts=True)
    return created, len(changed_parties)


# ---------------------------------------------------------------- joining duplicates
@transaction.atomic
def merge(source, target):
    """Move everything of `source` (a duplicate) onto `target`, keep its name as another name of
    `target` so future book lines find it, fill target's empty details, then delete `source`."""
    model = type(source)
    if source.pk == target.pk or model is not type(target):
        raise ValueError('cannot merge a card into itself')
    kind = KIND_OF[model]
    field = FIELD[kind]
    for rel in model._meta.related_objects:
        related = rel.related_model._default_manager
        if rel.many_to_many:
            for obj in related.filter(**{rel.field.name: source}):
                getattr(obj, rel.field.name).remove(source)
                getattr(obj, rel.field.name).add(target)
        elif rel.one_to_one and related.filter(**{rel.field.name: target}).exists():
            related.filter(**{rel.field.name: source}).delete()     # the target keeps its own (e.g. client settings)
        else:
            related.filter(**{rel.field.name: source}).update(**{rel.field.name: target})
    key = name_key(source.name)
    if key and key != name_key(target.name):
        NameAlias.objects.update_or_create(kind=kind, name_key=key[:255],
                                           defaults={'name': source.name[:255], field: target})
    changed = []
    for f in ('code', 'tax_id', 'tax_office', 'phone', 'email', 'address', 'city', 'contact_person'):
        if hasattr(target, f) and not getattr(target, f) and getattr(source, f, None):
            setattr(target, f, getattr(source, f))
            changed.append(f)
    source.delete()
    if changed:
        target.save(update_fields=changed)
    return target


def similar_parties(party, limit=8):
    """Other cards that are probably the same company: the same first two words, or one name starts the other."""
    key, words = name_key(party.name), _words(clean_name(party.name))[:2]
    out = []
    for other in type(party).objects.exclude(pk=party.pk).order_by('name'):
        other_key = name_key(other.name)
        same_start = len(words) == 2 and _words(clean_name(other.name))[:2] == words
        prefix = min(len(key), len(other_key)) >= 4 and (other_key.startswith(key) or key.startswith(other_key))
        if same_start or prefix:
            out.append(other)
            if len(out) >= limit:
                break
    return out
