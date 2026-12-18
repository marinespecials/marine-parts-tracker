/* Voice notes for the engineer's day page.
   One button: the browser listens and writes the Greek text (Web Speech API, Chrome / Android).
   Only the text is saved, no sound file, so the database stays small. The text stays editable;
   if the phone can't transcribe, he types it or uses the keyboard's own microphone. */
(function () {
    'use strict';
    var box = document.querySelector('[data-recorder]');
    if (!box) return;
    var T = window.REC_TEXT || {};
    var $ = function (sel) { return box.querySelector(sel); };
    var btn = $('[data-rec-toggle]'), status = $('[data-rec-status]'), hint = $('[data-rec-hint]');
    var timeEl = $('[data-rec-time]'), result = $('[data-rec-result]');
    var textEl = $('[data-rec-text]'), target = $('[data-rec-target]');
    var saveBtn = $('[data-rec-save]'), discardBtn = $('[data-rec-discard]');
    var csrf = (box.querySelector('input[name=csrfmiddlewaretoken]') || {}).value || '';

    var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    var recog = null, finalText = '', recording = false, started = 0, timer = null;

    function showText(interim) {
        textEl.value = (finalText + (interim ? ' ' + interim : '')).trim();
    }

    function openTextBox(message) {
        status.textContent = message;
        result.hidden = false;
        textEl.focus();
    }

    function tick() {
        var s = Math.round((Date.now() - started) / 1000);
        timeEl.textContent = Math.floor(s / 60) + ':' + ('0' + (s % 60)).slice(-2);
    }

    function setRecording(on) {
        recording = on;
        box.classList.toggle('is-recording', on);
        btn.setAttribute('aria-label', on ? T.stop : T.start);
        timeEl.hidden = !on;
        if (on) { started = Date.now(); tick(); timer = setInterval(tick, 500); }
        else clearInterval(timer);
    }

    function start() {
        finalText = ''; textEl.value = ''; result.hidden = true;
        if (!SR) { openTextBox(T.noSpeechHere); return; }  // e.g. some iPhones: keyboard microphone instead
        recog = new SR();
        recog.lang = document.documentElement.lang === 'en' ? 'en-US' : 'el-GR';
        recog.continuous = true;
        recog.interimResults = true;
        recog.onresult = function (e) {
            var interim = '';
            for (var i = e.resultIndex; i < e.results.length; i++) {
                var t = e.results[i][0].transcript;
                if (e.results[i].isFinal) finalText = (finalText + ' ' + t).trim();
                else interim += t;
            }
            showText(interim);
        };
        recog.onerror = function (e) {
            if (e.error === 'not-allowed' || e.error === 'service-not-allowed' || e.error === 'audio-capture') {
                recog = null;
                setRecording(false);
                openTextBox(T.noMic);
            }
        };
        // phones end recognition after a pause: start it again while still listening
        recog.onend = function () {
            if (recording && recog) { try { recog.start(); } catch (err) { /* already running */ } }
        };
        try { recog.start(); } catch (err) { recog = null; openTextBox(T.noSpeechHere); return; }
        setRecording(true);
        status.textContent = T.listening;
    }

    function stop() {
        setRecording(false);
        if (recog) { var r = recog; recog = null; try { r.stop(); } catch (err) { /* stopped */ } }
        showText('');
        result.hidden = false;
        status.textContent = T.stopped;
        if (!textEl.value) hint.textContent = T.noSpeech;
        textEl.focus();
    }

    btn.addEventListener('click', function () { recording ? stop() : start(); });

    discardBtn.addEventListener('click', function () {
        if (recording) stop();
        textEl.value = ''; result.hidden = true;
        status.textContent = status.getAttribute('data-idle');
        hint.textContent = hint.getAttribute('data-idle');
    });

    saveBtn.addEventListener('click', function () {
        if (recording) stop();
        if (!textEl.value.trim()) { textEl.focus(); return; }
        var fd = new FormData();
        fd.append('transcript', textEl.value.trim());
        fd.append('date', box.getAttribute('data-date'));
        fd.append('job', target.value);
        if (box.getAttribute('data-engineer')) fd.append('engineer', box.getAttribute('data-engineer'));
        saveBtn.disabled = true;
        status.textContent = T.saving;
        fetch(box.getAttribute('data-upload'), {
            method: 'POST', body: fd, credentials: 'same-origin', headers: { 'X-CSRFToken': csrf }
        }).then(function (r) {
            return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || T.failed); return j; });
        }).then(function (j) {
            window.location.href = j.url;
        }).catch(function (err) {
            saveBtn.disabled = false;
            status.textContent = err.message || T.failed;
        });
    });

    // keep the starting text so "Discard" can put it back
    status.setAttribute('data-idle', status.textContent);
    hint.setAttribute('data-idle', hint.textContent);
})();
