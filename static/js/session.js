/* Signs people out when they leave: after a few minutes without activity, or
 * once the last InkPro tab has been closed. Loaded by
 * templates/main/partials/_session_guard.html on every page, Django admin
 * included.
 *
 * The server enforces the time limit by itself (IdleSignOutMiddleware); this
 * script is what lets typing and scrolling count as activity, warns before
 * the time is up, and clears the screen when it is.
 *
 * Closing a tab: a browser gives no reliable "closed" event (moving to the
 * next page looks the same), so each tab keeps a note of when it was last
 * open, in sessionStorage, which belongs to that one tab. A signed-in page
 * that opens in a tab with no recent note was not reached from an open InkPro
 * tab; if no other InkPro tab answers either, they had all been closed, and
 * the session ends before the page is shown.
 */
(function () {
  'use strict';

  var tag = document.currentScript;
  var signedIn = tag.hasAttribute('data-end');
  var limit = Number(tag.dataset.idle) * 1000;
  var warnFor = Math.min(30000, limit / 3);
  var pingEvery = Math.min(20000, limit / 6);
  /** Longest gap between one page of a tab closing and the next one opening. */
  var TAB_GAP = 15000;

  var TAB = 'ink-tab';
  var ACTIVE = 'ink-active';
  var memory = {};
  function read(store, key) {
    try { return Number(window[store].getItem(key)) || 0; } catch (e) { return memory[key] || 0; }
  }
  function write(store, key, value) {
    memory[key] = value;
    try { window[store].setItem(key, String(value)); } catch (e) { /* private mode: this page only */ }
  }

  var sinceOpen = Date.now() - read('sessionStorage', TAB);
  function stillOpen() { write('sessionStorage', TAB, Date.now()); }
  window.addEventListener('pagehide', stillOpen);

  if (!signedIn) { // only the note, so that signing in from here carries on
    stillOpen();
    setInterval(stillOpen, 1000);
    return;
  }

  var ended = false;
  /** Leaves by posting a form, so signing out and leaving are one step. */
  function end(reason) {
    if (ended) return;
    ended = true;
    document.documentElement.style.visibility = 'hidden';
    var form = document.createElement('form');
    form.method = 'post';
    form.action = tag.dataset.end;
    var values = { reason: reason, next: location.pathname + location.search };
    Object.keys(values).forEach(function (name) {
      var input = document.createElement('input');
      input.type = 'hidden';
      input.name = name;
      input.value = values[name];
      form.appendChild(input);
    });
    document.documentElement.appendChild(form);
    form.submit();
  }

  var channel = 'BroadcastChannel' in window ? new BroadcastChannel('ink-tabs') : null;

  function watch() {
    var lastPing = Date.now();
    var uploadingUntil = 0;
    var warning = null;

    stillOpen();
    write('localStorage', ACTIVE, Date.now()); // opening a page is activity

    if (channel) {
      channel.addEventListener('message', function (event) {
        if (event.data === 'anyone?' && !ended) channel.postMessage('here');
      });
    }

    /** Shared by every tab: being busy in one keeps the others signed in. */
    function idleFor() { return Date.now() - read('localStorage', ACTIVE); }

    function active() {
      if (ended) return;
      var idle = idleFor();
      // Checked first: a laptop waking up must not be revived by a mouse move.
      if (idle >= limit) end('idle');
      else if (idle > 1000 || warning) {
        write('localStorage', ACTIVE, Date.now());
        warn(0);
      }
    }
    ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart', 'scroll', 'input'].forEach(function (name) {
      window.addEventListener(name, active, { passive: true, capture: true });
    });

    // A big artwork upload can outlast the limit with nobody touching anything.
    window.addEventListener('submit', function (event) {
      var files = event.target.querySelectorAll('input[type="file"]');
      if (!event.defaultPrevented && Array.prototype.some.call(files, function (f) { return f.files.length; })) {
        uploadingUntil = Date.now() + 10 * 60 * 1000;
      }
    });

    /** Tells the server someone is here, and finds out if it disagrees. */
    function ping() {
      lastPing = Date.now();
      fetch(tag.dataset.ping, { credentials: 'same-origin', cache: 'no-store' })
        .then(function (response) { return response.json(); })
        .then(function (state) {
          if (state.signed_in || ended) return;
          ended = true;
          location.replace(location.pathname + location.search);
        })
        .catch(function () {}); // offline: the limit still applies
    }

    function warn(seconds) {
      if (!seconds) {
        if (warning) warning.remove();
        warning = null;
        return;
      }
      if (!warning) {
        warning = document.createElement('div');
        warning.setAttribute('role', 'alert');
        warning.id = 'ink-idle-warning';
        warning.style.cssText = 'position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:2147483647;'
          + 'max-width:92vw;padding:16px 22px;border-radius:14px;background:#FFD200;color:#0A0A0A;'
          + 'font:700 15px/1.4 Inter,system-ui,sans-serif;box-shadow:0 12px 40px rgba(0,0,0,.5);text-align:center';
        warning.appendChild(document.createTextNode('Still there? You’ll be signed out in '));
        var count = document.createElement('span');
        count.setAttribute('aria-live', 'off'); // announced once, not every second
        warning.appendChild(count);
        warning.appendChild(document.createTextNode('. Move the mouse or press a key to stay signed in.'));
        document.body.appendChild(warning);
      }
      warning.querySelector('span').textContent = seconds + (seconds === 1 ? ' second' : ' seconds');
    }

    function tick() {
      if (ended) return;
      stillOpen();
      if (Date.now() < uploadingUntil) write('localStorage', ACTIVE, Date.now());
      var left = limit - idleFor();
      if (left <= 0) { end('idle'); return; }
      warn(left <= warnFor ? Math.ceil(left / 1000) : 0);
      if (Date.now() - lastPing >= pingEvery && read('localStorage', ACTIVE) > lastPing) ping();
    }
    setInterval(tick, 1000);
    document.addEventListener('visibilitychange', tick);

    // Back can bring up a stored copy of a page after signing out.
    window.addEventListener('pageshow', function (event) {
      var entry = performance.getEntriesByType && performance.getEntriesByType('navigation')[0];
      if (event.persisted || (entry && entry.type === 'back_forward')) ping();
    });
  }

  if (sinceOpen < TAB_GAP || !channel) {
    watch();
    return;
  }

  // A new tab. Keep the page out of sight until another open tab answers.
  document.documentElement.style.visibility = 'hidden';
  var answered = false;
  function onAnswer(event) {
    if (event.data !== 'here' || answered || ended) return;
    answered = true;
    channel.removeEventListener('message', onAnswer);
    document.documentElement.style.visibility = '';
    watch();
  }
  channel.addEventListener('message', onAnswer);
  channel.postMessage('anyone?');
  setTimeout(function () { if (!answered) end('closed'); }, 800);
})();
