/* Marine Specials — small page behaviours. No framework needed. */
(function () {
    'use strict';
    var root = document.documentElement;
    var TEXT = window.MS_TEXT || { inStock: 'in stock', copied: 'Copied', savedHere: 'Saved on this device' };

    // ---- Theme (initial value is set inline in <head> to avoid a flash) ----
    function setTheme(theme) {
        root.setAttribute('data-theme', theme);
        try { localStorage.setItem('ms-theme', theme); } catch (e) { /* private mode */ }
        document.dispatchEvent(new CustomEvent('themechange', { detail: theme }));
    }
    document.addEventListener('click', function (e) {
        var t = e.target.closest('[data-theme-toggle]');
        if (t) setTheme(root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark');
    });

    // ---- Mobile navigation ----
    document.addEventListener('click', function (e) {
        if (e.target.closest('[data-nav-toggle]')) {
            if (window.matchMedia('(max-width: 900px)').matches) document.body.classList.toggle('nav-open');
            else {
                var rail = root.getAttribute('data-nav') !== 'rail';
                if (rail) root.setAttribute('data-nav', 'rail'); else root.removeAttribute('data-nav');
                try { localStorage.setItem('ms-nav', rail ? 'rail' : ''); } catch (err) { /* private mode */ }
                window.dispatchEvent(new Event('resize'));
            }
        }
        if (e.target.closest('.backdrop')) document.body.classList.remove('nav-open');
    });

    // names as tooltips, for when the menu is folded to icons
    document.querySelectorAll('.nav a').forEach(function (a) {
        if (a.title) return;
        a.title = Array.prototype.filter.call(a.childNodes, function (n) { return n.nodeType === 3; })
            .map(function (n) { return n.textContent.trim(); }).join(' ').trim();
    });

    // ---- Section links on a card: <nav data-spy> marks the section on screen ----
    var spy = document.querySelector('[data-spy]');
    if (spy) {
        var links = Array.prototype.slice.call(spy.querySelectorAll('a[href^="#"]'));
        var mark = function () {
            var current = links[0], line = spy.getBoundingClientRect().bottom + 40;
            links.forEach(function (l) {
                var sec = document.querySelector(l.getAttribute('href'));
                if (sec && sec.getBoundingClientRect().top <= line) current = l;
            });
            if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2 && window.scrollY > 0) current = links[links.length - 1];
            links.forEach(function (l) { l.classList.toggle('active', l === current); });
        };
        window.addEventListener('scroll', mark, { passive: true });
        mark();
    }

    // ---- Close open dropdowns when clicking elsewhere ----
    document.addEventListener('click', function (e) {
        document.querySelectorAll('details.dropdown[open]').forEach(function (d) {
            if (!d.contains(e.target)) d.removeAttribute('open');
        });
    });

    // ---- Keyboard: "/" focuses search, Esc closes menus ----
    document.addEventListener('keydown', function (e) {
        var tag = (document.activeElement && document.activeElement.tagName) || '';
        if (e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test(tag)) {
            var s = document.getElementById('global-search');
            if (s) { e.preventDefault(); s.focus(); s.select(); }
        }
        if (e.key === 'Escape') {
            document.body.classList.remove('nav-open');
            document.querySelectorAll('details.dropdown[open]').forEach(function (d) { d.removeAttribute('open'); });
        }
    });

    // ---- Confirm dangerous actions: <form data-confirm="..."> ----
    document.addEventListener('submit', function (e) {
        var f = e.target;
        var msg = f.getAttribute('data-confirm') || (e.submitter && e.submitter.getAttribute('data-confirm'));
        if (msg && !window.confirm(msg)) { e.preventDefault(); return; }
        // stop double-submits (they would double-deduct stock)
        if (f.dataset.submitting) { e.preventDefault(); return; }
        if ((f.method || '').toLowerCase() === 'post') {
            f.dataset.submitting = '1';
            setTimeout(function () { delete f.dataset.submitting; }, 4000);
        }
    }, true);

    // ---- Auto-submit selects: <select data-autosubmit> ----
    document.addEventListener('change', function (e) {
        if (e.target.matches('select[data-autosubmit]')) e.target.form.requestSubmit ? e.target.form.requestSubmit() : e.target.form.submit();
    });

    // ---- Whole table rows clickable: <tr data-href="..."> ----
    document.addEventListener('click', function (e) {
        var row = e.target.closest('tr[data-href]');
        if (!row || e.target.closest('a, button, input, select, textarea, label, form, summary, details')) return;
        if (e.metaKey || e.ctrlKey) window.open(row.dataset.href, '_blank');
        else window.location = row.dataset.href;
    });

    // ---- Phones: a table too wide for the screen shows each row as a block with its column names ----
    var phone = window.matchMedia('(max-width: 700px)');
    function nameCells(table) {
        var heads = [];
        Array.prototype.forEach.call(table.tHead.rows[0].cells, function (th) {
            for (var i = 0; i < th.colSpan; i++) heads.push(th.textContent.trim());
        });
        Array.prototype.forEach.call(table.rows, function (row) {
            if (row.parentNode === table.tHead) return;
            var col = 0, titled = false;
            Array.prototype.forEach.call(row.cells, function (cell) {
                var label = heads[col] || '';
                col += cell.colSpan;
                if (cell.classList.contains('check-col')) { row.classList.add('has-check'); return; }
                var link = cell.querySelector('a');
                var onlyArrow = !cell.querySelector('input, select, button, img') && (!link || link.getAttribute('href') === row.getAttribute('data-href'));
                if (!cell.textContent.trim() && onlyArrow) { cell.classList.add('cell-empty'); return; }
                if (!titled) { cell.classList.add('cell-title'); titled = !!cell.textContent.trim(); }
                else if (label) cell.setAttribute('data-label', label);
                else cell.classList.add('cell-plain');
            });
        });
    }
    function fitTables() {
        document.querySelectorAll('.table-wrap > .table').forEach(function (table) {
            if (!table.tHead || table.tHead.rows.length !== 1) return;
            table.classList.remove('table-stack');
            var wrap = table.parentNode;
            if (!phone.matches || !wrap.clientWidth || wrap.scrollWidth <= wrap.clientWidth + 1) return;
            nameCells(table);
            table.classList.add('table-stack');
        });
    }
    var lastWidth = window.innerWidth;
    fitTables();
    window.addEventListener('load', fitTables);
    window.addEventListener('resize', function () {
        if (window.innerWidth !== lastWidth) { lastWidth = window.innerWidth; fitTables(); }
    });
    document.addEventListener('toggle', function (e) {
        if (phone.matches && e.target.querySelector && e.target.querySelector('.table-wrap')) fitTables();
    }, true);

    // ---- Part pickers: fill every <select data-parts> from one JSON list ----
    // (keeps pages small — the parts list is sent once instead of once per row)
    var partsData = document.getElementById('parts-data');
    if (partsData) {
        var parts = JSON.parse(partsData.textContent);
        document.querySelectorAll('select[data-parts]').forEach(function (sel) {
            var mode = sel.getAttribute('data-parts');
            var frag = document.createDocumentFragment();
            parts.forEach(function (p) {
                var o = document.createElement('option');
                o.value = p.id;
                var label = p.name + (p.code ? ' (' + p.code + ')' : '');
                if (mode === 'price') label += ' · ' + fmt(p.price) + ' € · ' + p.qty + ' ' + TEXT.inStock;
                else if (mode === 'stock') label += ' · ' + p.qty + ' ' + TEXT.inStock;
                o.textContent = label;
                // orders/invoices fill in the selling price; purchase orders fill in what the supplier charges
                o.dataset.cost = mode === 'price' ? p.price : p.cost;
                frag.appendChild(o);
            });
            sel.appendChild(frag);
            // pre-fill the price box with the part's cost when a part is picked
            var priceInput = sel.form && sel.form.querySelector('[data-price-target]');
            if (priceInput) sel.addEventListener('change', function () {
                var opt = sel.options[sel.selectedIndex];
                if (opt && opt.dataset.cost && !priceInput.dataset.touched) priceInput.value = opt.dataset.cost;
            });
            if (priceInput) priceInput.addEventListener('input', function () { priceInput.dataset.touched = '1'; });
            makeSearchable(sel, parts, mode);
        });
    }

    // ---- Searchable picker: type part name or code instead of scrolling a long list ----
    // The original <select> stays in the form (hidden) and keeps the chosen value.
    function fmt(n) { return root.lang === 'el' ? String(n).replace('.', ',') : String(n); }
    function norm(t) { return (t || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, ''); }
    function makeSearchable(sel, parts, mode) {
        var wrap = document.createElement('div');
        wrap.className = 'combo';
        var input = document.createElement('input');
        input.type = 'text';
        input.className = 'combo-input';
        input.autocomplete = 'off';
        input.placeholder = sel.options[0] ? sel.options[0].textContent : '';
        input.setAttribute('role', 'combobox');
        input.setAttribute('aria-autocomplete', 'list');
        input.setAttribute('aria-expanded', 'false');
        if (sel.getAttribute('style')) input.setAttribute('style', sel.getAttribute('style'));
        if (sel.id) { input.id = sel.id; sel.removeAttribute('id'); }  // keeps <label for=...> working
        if (sel.required) { input.required = true; sel.required = false; }
        var clear = document.createElement('button');
        clear.type = 'button';
        clear.className = 'combo-clear';
        clear.setAttribute('aria-label', TEXT.clear || 'Clear');
        clear.innerHTML = '&times;';
        var list = document.createElement('ul');
        list.className = 'combo-list';
        list.setAttribute('role', 'listbox');
        list.hidden = true;
        sel.style.display = 'none';
        sel.parentNode.insertBefore(wrap, sel);
        wrap.appendChild(input); wrap.appendChild(clear); wrap.appendChild(list); wrap.appendChild(sel);

        var shown = [], active = -1;
        function meta(p) {
            return fmt(mode === 'price' ? p.price : p.cost) + ' € · ' + p.qty + ' ' + TEXT.inStock;
        }
        function highlight() {
            Array.prototype.forEach.call(list.children, function (li, i) { li.classList.toggle('on', i === active); });
            var on = list.children[active];
            if (on && on.scrollIntoView) on.scrollIntoView({ block: 'nearest' });
        }
        function open(query) {
            var words = norm(query).split(/\s+/).filter(Boolean);
            shown = parts.filter(function (p) {
                var hay = norm(p.name + ' ' + p.code);
                return words.every(function (w) { return hay.indexOf(w) >= 0; });
            }).slice(0, 60);
            list.innerHTML = '';
            if (!shown.length) {
                var none = document.createElement('li');
                none.className = 'none';
                none.textContent = TEXT.noMatch || 'No matching parts';
                list.appendChild(none);
            }
            shown.forEach(function (p, i) {
                var li = document.createElement('li');
                li.setAttribute('role', 'option');
                var name = document.createElement('span');
                name.textContent = p.name + (p.code ? ' (' + p.code + ')' : '');
                var small = document.createElement('small');
                small.textContent = meta(p);
                li.appendChild(name); li.appendChild(small);
                li.addEventListener('mousedown', function (e) { e.preventDefault(); choose(p); });
                list.appendChild(li);
            });
            active = shown.length ? 0 : -1;
            list.hidden = false;
            input.setAttribute('aria-expanded', 'true');
            highlight();
        }
        function close() { list.hidden = true; input.setAttribute('aria-expanded', 'false'); }
        function choose(p) {
            sel.value = String(p.id);
            input.value = p.name + (p.code ? ' (' + p.code + ')' : '');
            wrap.classList.add('has-value');
            close();
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        }
        input.addEventListener('focus', function () { open(wrap.classList.contains('has-value') ? '' : input.value); });
        input.addEventListener('input', function () {
            if (wrap.classList.contains('has-value')) { sel.value = ''; wrap.classList.remove('has-value'); }
            open(input.value);
        });
        input.addEventListener('keydown', function (e) {
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault();
                if (list.hidden) return open(input.value);
                if (shown.length) active = (active + (e.key === 'ArrowDown' ? 1 : shown.length - 1)) % shown.length;
                highlight();
            } else if (e.key === 'Enter' && !list.hidden && active >= 0) {
                e.preventDefault();
                choose(shown[active]);
            } else if (e.key === 'Escape') {
                close();
            }
        });
        input.addEventListener('blur', function () { setTimeout(close, 120); });
        clear.addEventListener('click', function () {
            sel.value = ''; input.value = ''; wrap.classList.remove('has-value'); input.focus();
        });
    }

    // ---- Notes saved on this device: <textarea data-local-notes="key"> ----
    document.querySelectorAll('textarea[data-local-notes]').forEach(function (ta) {
        var key = 'ms-notes-' + ta.getAttribute('data-local-notes');
        try { ta.value = localStorage.getItem(key) || ''; } catch (e) { }
        var status = document.querySelector('[data-notes-status="' + ta.getAttribute('data-local-notes') + '"]');
        var timer;
        ta.addEventListener('input', function () {
            clearTimeout(timer);
            timer = setTimeout(function () {
                try { localStorage.setItem(key, ta.value); if (status) status.textContent = TEXT.savedHere; } catch (e) { }
            }, 400);
        });
    });

    // ---- Copy buttons: <button data-copy="#elementId"> ----
    document.addEventListener('click', function (e) {
        var b = e.target.closest('[data-copy]');
        if (!b) return;
        var el = document.querySelector(b.getAttribute('data-copy'));
        if (!el) return;
        var text = el.value !== undefined ? el.value : el.textContent;
        var done = function () { var old = b.innerHTML; b.textContent = TEXT.copied; setTimeout(function () { b.innerHTML = old; }, 1800); };
        if (navigator.clipboard) navigator.clipboard.writeText(text).then(done);
        else { el.select(); document.execCommand('copy'); done(); }
    });

    // ---- Toasts fade out ----
    setTimeout(function () {
        document.querySelectorAll('.toast').forEach(function (t) {
            t.style.transition = 'opacity .4s'; t.style.opacity = 0;
            setTimeout(function () { t.remove(); }, 400);
        });
    }, 5000);
    document.addEventListener('click', function (e) {
        var b = e.target.closest('.toast button');
        if (b) b.parentElement.remove();
    });

    // ---- Lists with tick boxes: tick all, and how many (and how much) is ticked ----
    document.querySelectorAll('form[data-tick]').forEach(function (form) {
        var all = form.querySelector('[data-check-all]'), out = form.querySelector('[data-checked-count]');
        if (!all || !out) return;
        function update() {
            var ticked = form.querySelectorAll('input[name=ids]:checked'), sum = 0, money = false;
            ticked.forEach(function (b) { if (b.dataset.amount) { money = true; sum += Number(b.dataset.amount); } });
            out.textContent = !ticked.length ? '' : ticked.length + ' ✓' +
                (money ? '  ' + sum.toLocaleString('el-GR', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' €' : '');
        }
        all.addEventListener('change', function () {
            form.querySelectorAll('input[name=ids]').forEach(function (b) { b.checked = all.checked; });
            update();
        });
        form.addEventListener('change', update);
        update();
    });

    // ---- Chart.js helpers that follow the theme ----
    window.MS = window.MS || {};
    window.MS.css = function (name) { return getComputedStyle(root).getPropertyValue(name).trim(); };
    window.MS.palette = function () {
        return ['--chart-1', '--chart-2', '--chart-3', '--chart-4', '--chart-5', '--chart-6'].map(window.MS.css);
    };
    window.MS.chart = function (canvasId, buildConfig) {
        var el = document.getElementById(canvasId);
        if (!el || !window.Chart) return;
        var chart;
        function draw() {
            if (chart) chart.destroy();
            Chart.defaults.color = window.MS.css('--text-2');
            Chart.defaults.borderColor = window.MS.css('--border');
            Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
            chart = new Chart(el, buildConfig(window.MS.palette()));
        }
        draw();
        document.addEventListener('themechange', draw);
    };
})();
