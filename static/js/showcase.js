/* Homepage service showcase: the service cards' choices, and when to bring
 * in the 3D views.
 *
 * Talks to the 3D module (showcase3d.js) only through window events, so the
 * page works the same whether or not the module ever loads:
 *
 *   showcase:pick        {slug, key, value}         a choice made in a card
 *   showcase:stage-pick  {slug, key, value, label}  a choice made in a 3D view
 *                                                   (a tee tapped on the rail)
 *
 * Loaded in <head>, before Alpine's deferred script, so the component is
 * registered by the time Alpine walks the page.
 */
(function () {
  'use strict';

  document.addEventListener('alpine:init', function () {
    window.Alpine.data('showcaseItem', function (state) {
      return {
        slug: state.slug,
        picks: state.picks,
        labels: state.labels,
        names: state.names,

        init: function () {
          var self = this;
          window.addEventListener('showcase:stage-pick', function (event) {
            var d = event.detail;
            if (d.slug !== self.slug) return;
            self.picks[d.key] = d.value;
            self.labels[d.key] = d.label;
          });
        },

        pick: function (key, value, label) {
          this.picks[key] = value;
          this.labels[key] = label;
          window.dispatchEvent(new CustomEvent('showcase:pick', {
            detail: { slug: this.slug, key: key, value: value },
          }));
        },

        /** The quote builder for this service, with the picks as its brief. */
        quoteUrl: function () {
          var base = this.$root.dataset.quoteUrl;
          var self = this;
          var parts = Object.keys(this.picks)
            .filter(function (key) { return String(self.labels[key] || '').trim(); })
            .map(function (key) { return self.names[key] + ': ' + self.labels[key]; });
          if (!parts.length) return base;
          return base + '?brief=' + encodeURIComponent('From the homepage preview: ' + parts.join('; '));
        },
      };
    });
  });

  /** Reasons to keep the photos rather than load WebGL. Mirrors the hero
   * layer's gate (inkpro3d-loader.js), minus reduced motion: the showcase
   * is driven by the visitor, and with reduced motion its scenes simply hold
   * still instead of swaying and spinning. */
  function decline() {
    var connection = navigator.connection || {};
    if (connection.saveData) return 'save-data';
    if (/(^|-)2g$/.test(connection.effectiveType || '')) return 'slow-network';
    if (navigator.deviceMemory && navigator.deviceMemory < 2) return 'low-memory';
    try {
      var probe = document.createElement('canvas');
      var gl = probe.getContext('webgl2') || probe.getContext('webgl');
      if (!gl) return 'no-webgl';
    } catch (error) {
      return 'webgl-probe-failed';
    }
    return null;
  }

  /** decline(), asked once: its WebGL probe costs a context each time. */
  var declined;
  function declineOnce() {
    if (declined === undefined) declined = decline();
    return declined;
  }

  /** The car (Vehicle Decals) is by far the biggest download on the page, so
   * it is fetched as soon as the page is read, alongside everything else,
   * rather than when its card or its turn in the hero comes up.
   * showcase3d.js picks the bytes up from window.inkCarFile. A plain fetch,
   * not a <link rel="preload">: a preload would hold up the page's load
   * event, and with it the rest of the 3D. */
  function prefetchCar() {
    if (window.inkCarFile || declineOnce()) return;
    var script = document.getElementById('showcase-config');
    if (!script || !window.fetch) return;
    var config = JSON.parse(script.textContent);
    var wanted = config.car && (config.services || []).some(function (s) { return s.scene === 'car'; });
    if (!wanted) return;
    window.inkCarFile = fetch(config.car).then(function (response) {
      if (!response.ok) throw new Error('car.glb: HTTP ' + response.status);
      return response.arrayBuffer();
    });
    window.inkCarFile.catch(function () {}); // the 3D falls back to loading it itself
  }

  function quality() {
    var coarse = window.matchMedia('(pointer: coarse)').matches;
    var small = Math.min(window.innerWidth, window.innerHeight) < 820;
    var modest = (navigator.deviceMemory || 8) < 8 || (navigator.hardwareConcurrency || 8) < 6;
    return (coarse && small) || modest ? 'low' : 'high';
  }

  function boot(root) {
    var reason = declineOnce();
    var hero = document.querySelector('[data-hero-stage]');
    if (reason || !window.SHOWCASE_MODULE) {
      root.setAttribute('data-3d', 'skipped:' + (reason || 'no-module'));
      if (hero) hero.setAttribute('data-3d', 'skipped');
      return;
    }
    var config = JSON.parse(document.getElementById('showcase-config').textContent);
    root.setAttribute('data-3d', 'loading');
    import(window.SHOWCASE_MODULE)
      .then(function (module) {
        module.init({
          root: root,
          config: config,
          quality: quality(),
        });
        root.setAttribute('data-3d', 'ready');
      })
      .catch(function (error) {
        // Keep the photos. A CDN hiccup must never cost a visitor the page.
        root.setAttribute('data-3d', 'failed');
        if (hero) hero.setAttribute('data-3d', 'failed');
        if (window.console) console.warn('Showcase 3D unavailable:', error);
      });
  }

  function init() {
    var root = document.querySelector('[data-showcase]');
    if (!root) return;
    if (!('IntersectionObserver' in window)) return; // photos only
    prefetchCar();
    // The hero at the top shows the same scenes: with it on the page, fetch
    // three.js as soon as the page has loaded. (The cards' scenes are still
    // each built only as they come near.)
    if (document.querySelector('[data-hero-stage]')) {
      if (document.readyState === 'complete') boot(root);
      else window.addEventListener('load', function () { boot(root); });
      return;
    }
    // Otherwise fetch three.js only once the section is getting close.
    var near = new IntersectionObserver(function (entries) {
      if (entries.some(function (entry) { return entry.isIntersecting; })) {
        near.disconnect();
        boot(root);
      }
    }, { rootMargin: '600px 0px' });
    near.observe(root);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
