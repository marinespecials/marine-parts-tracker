"""Price history from the invoices themselves: every line of every myDATA document with an item and a quantity.
Buying prices per supplier and selling prices per client, over time, each linked to its invoice."""
from collections import defaultdict
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render

from tracker.models import Customer, Supplier

from . import mydata
from .models import MyDataDoc, MyDataLine

PCT = Decimal('100')
# charges that ride along on invoices and are not items: recycling fees, bags
NOT_ITEMS = ('ΕΙΣΦ', 'ΣΑΚΟΥΛ')


def priced_lines():
    """Lines that say what was bought or sold: with a description, a quantity and an amount."""
    return (MyDataLine.objects.filter(quantity__gt=0).exclude(description='').exclude(net=0)
            .exclude(doc__status__in=[MyDataDoc.CANCELLED]).exclude(doc__invoice_type__in=['5.1', '5.2'])
            .exclude(_not_items()).select_related('doc', 'doc__book'))


def _not_items():
    q = Q(pk__in=[])
    for word in NOT_ITEMS:
        q |= Q(key__contains=word)
    return q


def card_ids():
    """ΑΦΜ -> (client id, supplier id), for links to the cards."""
    ids = defaultdict(lambda: [None, None])
    for pk, vat in Customer.objects.exclude(tax_id='').values_list('id', 'tax_id'):
        ids[vat][0] = ids[vat][0] or pk
    for pk, vat in Supplier.objects.exclude(tax_id='').values_list('id', 'tax_id'):
        ids[vat][1] = ids[vat][1] or pk
    return ids


def _change(new, old):
    if not old:
        return None
    return ((new - old) * PCT / old).quantize(Decimal('0.1'))


def search(lines, q):
    for word in mydata.plain(q).replace('.', ' ').split():
        lines = lines.filter(Q(key__contains=word) | Q(item_code__icontains=word))
    return lines


def items_summary(lines):
    """One row per item (same description): last buying and selling price and how it moved."""
    items = {}
    for line in lines.order_by('doc__date', 'id'):
        it = items.setdefault(line.key, {'key': line.key, 'name': line.description, 'code': line.item_code,
                                         'buys': [], 'sells': [], 'last': line.doc.date})
        it['last'] = line.doc.date
        it['name'] = line.description
        it['code'] = line.item_code or it['code']
        (it['sells'] if line.doc.direction == MyDataDoc.SALES else it['buys']).append(line)
    rows = []
    for it in items.values():
        row = {'key': it['key'], 'name': it['name'], 'code': it['code'], 'last': it['last'],
               'n': len(it['buys']) + len(it['sells'])}
        for side in ('buys', 'sells'):
            lst = it[side]
            if lst:
                last = lst[-1]
                row[side[:-1]] = {'price': last.unit_price, 'date': last.doc.date, 'who': last.doc.other_name,
                                  'change': _change(last.unit_price, lst[0].unit_price) if len(lst) > 1 else None}
        rows.append(row)
    rows.sort(key=lambda r: r['last'], reverse=True)
    return rows


def item_detail(lines, key):
    lines = list(lines.filter(key=key).order_by('doc__date', 'id'))
    ids = card_ids()
    previous = {}
    rows = []
    for line in lines:
        doc = line.doc
        side = 'sell' if doc.direction == MyDataDoc.SALES else 'buy'
        who = (side, doc.other_vat or doc.other_name)
        price = line.unit_price
        client_id, supplier_id = ids.get(doc.other_vat, (None, None)) if doc.other_vat else (None, None)
        rows.append({'line': line, 'doc': doc, 'side': side, 'price': price,
                     'change': _change(price, previous.get(who)),
                     'card': ('clients', client_id) if side == 'sell' and client_id else
                             ('suppliers', supplier_id) if side == 'buy' and supplier_id else None})
        previous[who] = price
    # chart: one series per supplier (buying) and one for all sales
    labels = sorted({r['doc'].date for r in rows})
    index = {d: i for i, d in enumerate(labels)}
    series = {}
    for r in rows:
        name = (r['doc'].other_name or r['doc'].other_vat)[:40] if r['side'] == 'buy' else 'sell'
        s = series.setdefault(name, [None] * len(labels))
        s[index[r['doc'].date]] = float(r['price'])
    chart = {'labels': [d.strftime('%d/%m/%y') for d in labels],
             'series': [{'label': k, 'data': v, 'sell': k == 'sell'} for k, v in series.items()]}
    buys = [r['price'] for r in rows if r['side'] == 'buy']
    sells = [r['price'] for r in rows if r['side'] == 'sell']
    stats = {
        'first_buy': buys[0] if buys else None, 'last_buy': buys[-1] if buys else None,
        'min_buy': min(buys) if buys else None, 'max_buy': max(buys) if buys else None,
        'last_sell': sells[-1] if sells else None,
        'buy_change': _change(buys[-1], buys[0]) if len(buys) > 1 else None,
        'margin': _change(sells[-1], buys[-1]) if buys and sells else None,
    }
    rows.reverse()
    return rows, chart, stats


def prices(request):
    lines = priced_lines()
    q = request.GET.get('q', '').strip()
    key = request.GET.get('item', '').strip()
    side = request.GET.get('side', '')
    if side == 'buy':
        lines = lines.filter(doc__direction=MyDataDoc.PURCHASES)
    elif side == 'sell':
        lines = lines.filter(doc__direction=MyDataDoc.SALES)
    ctx = {'q': q, 'side': side, 'tab': 'prices', 'has_lines': MyDataLine.objects.exists()}
    if key:
        rows, chart, stats = item_detail(lines, key)
        ctx.update({'item_key': key, 'rows': rows, 'chart': chart, 'stats': stats,
                    'item_name': rows[0]['line'].description if rows else key,
                    'item_code': next((r['line'].item_code for r in rows if r['line'].item_code), '')})
        return render(request, 'books/price_item.html', ctx)
    if q:
        lines = search(lines, q)
    page = Paginator(items_summary(lines), 50).get_page(request.GET.get('page'))
    ctx.update({'page': page, 'items': page.object_list})
    return render(request, 'books/prices.html', ctx)


def last_prices_for(party, which):
    """For a client / supplier card: the items on its invoices with the last price paid or charged."""
    if not party.tax_id:
        return []
    direction = MyDataDoc.SALES if which == 'clients' else MyDataDoc.PURCHASES
    lines = priced_lines().filter(doc__other_vat=party.tax_id, doc__direction=direction)
    rows = items_summary(lines)
    side = 'sell' if which == 'clients' else 'buy'
    return [r for r in rows if side in r][:30]
