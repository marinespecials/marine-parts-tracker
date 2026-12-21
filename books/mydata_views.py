"""The myDATA page of Έσοδα-Έξοδα: fetch documents from AADE, see what went where, add what is missing."""
from datetime import date

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from tracker.stock import log_activity

from . import mydata, mydata_import
from .models import Book, MyDataDoc, MyDataSync

STATE_KEY = 'mydata_run'
FIRST_YEARS = list(range(2021, date.today().year + 1))
RESULT_LABELS = {
    MyDataDoc.CREATED: gettext_lazy('new entries added to the books'),
    MyDataDoc.LINKED: gettext_lazy('matched to entries already in the books'),
    MyDataDoc.OUTSIDE: gettext_lazy('from the time of the Excel books, not found there: listed below to check'),
    MyDataDoc.SKIPPED: gettext_lazy('delivery notes and other documents without money for the books'),
    'cancelled': gettext_lazy('cancelled in myDATA'),
    'wrong_business': gettext_lazy('belonged to another ΑΦΜ and were left out'),
    'new_cards': gettext_lazy('new client / supplier cards'),
}


def mydata_page(request):
    if request.method == 'POST':
        start = None
        if request.POST.get('start_year', '').isdigit():
            start = date(int(request.POST['start_year']), 1, 1)
        tasks = mydata_import.plan_tasks(start)
        if not tasks:
            messages.error(request, _('No myDATA codes are set for the books.'))
            return redirect('books:mydata')
        request.session[STATE_KEY] = {'tasks': tasks, 'cont': None, 'counts': {}, 'errors': [], 'total': len(tasks),
                                      'pages': 0, 'wait': 0}
        return redirect('books:mydata_run')

    books = list(Book.objects.all())
    syncs = {(s.book_id, s.direction): s for s in MyDataSync.objects.all()}
    counts = mydata_import.summary()
    rows = [{
        'book': b, 'configured': bool(mydata.codes_for(b)), 'env': mydata.account_name(b),
        'sales': syncs.get((b.id, MyDataDoc.SALES)), 'purchases': syncs.get((b.id, MyDataDoc.PURCHASES)),
        'counts': counts.get(b.id, {}),
    } for b in books]
    groups = mydata_import.outside_groups()
    return render(request, 'books/mydata.html', {
        'rows': rows, 'tab': 'mydata', 'first_years': FIRST_YEARS,
        'never_fetched': not syncs,
        'groups': groups, 'n_outside': sum(len(g['docs']) for g in groups),
        'created': MyDataDoc.objects.filter(status=MyDataDoc.CREATED).select_related('book', 'entry')
                                     .order_by('-fetched_at', '-date')[:30],
        'running': STATE_KEY in request.session,
    })


def mydata_run(request):
    state = request.session.get(STATE_KEY)
    if not state:
        return redirect('books:mydata')
    if request.method == 'POST':
        done = mydata_import.run_round(state)
        request.session[STATE_KEY] = state
        if not done:
            return redirect('books:mydata_run')
        request.session.pop(STATE_KEY, None)
        counts = {k: v for k, v in state['counts'].items() if v}
        log_activity(request, 'mydata_fetch', ', '.join(f'{k} {v}' for k, v in counts.items()), reverse('books:mydata'))
        for err in state['errors']:
            messages.error(request, err)
        if counts:
            messages.success(request, _('myDATA: ') + '; '.join(f'{v} {RESULT_LABELS.get(k, k)}' for k, v in counts.items()))
        elif not state['errors']:
            messages.success(request, _('myDATA: nothing new.'))
        return redirect('books:mydata')
    total = state.get('total') or 1
    done_n = total - len(state['tasks'])
    current = state['tasks'][0] if state['tasks'] else None
    return render(request, 'books/mydata_working.html', {
        'done': done_n, 'total': total, 'percent': int(done_n * 100 / total), 'tab': 'mydata',
        'pages': state.get('pages', 0), 'wait': state.get('wait', 0),
        'found': sum(v for k, v in state['counts'].items() if k != 'new_cards'),
        'current_direction': dict(MyDataDoc.DIRECTIONS).get(current[1]) if current else None,
        'current_book': Book.objects.filter(pk=current[0]).first() if current else None,
    })


@require_POST
def mydata_cancel_run(request):
    request.session.pop(STATE_KEY, None)
    messages.info(request, _('Fetching stopped. What was fetched so far is kept.'))
    return redirect('books:mydata')


@require_POST
def mydata_check(request):
    """Documents left out of the book (OUTSIDE): add the ticked ones, or hide them (they are in the books)."""
    docs = list(MyDataDoc.objects.filter(pk__in=request.POST.getlist('ids'), status=MyDataDoc.OUTSIDE))
    if request.POST.get('action') == 'add':
        cards = mydata_import.Cards()
        for doc in docs:
            entry = mydata_import.add_outside(doc, request.user, cards)
            log_activity(request, 'book_entry_created', str(entry), reverse('books:entry_edit', args=[entry.id]))
        messages.success(request, _('Added to the books: %(n)s documents.') % {'n': len(docs)})
    else:
        MyDataDoc.objects.filter(pk__in=[d.pk for d in docs]).update(status=MyDataDoc.SKIPPED)
        messages.success(request, _('Hidden from the list: %(n)s documents.') % {'n': len(docs)})
    return redirect(reverse('books:mydata') + '#outside')
