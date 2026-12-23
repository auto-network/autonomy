// Bars by day, each readable by mouse, touch and keyboard: Organization
// settings → Network and the network's own numbers use the same ones. Styles:
// .net-bars, .net-bar, .net-axis in org-settings.css.
//
//   AutonomyDayBars.render(days, { label, hint })
//
// days: [{ day (seconds, UTC midnight), values: [n] or [n, m], text }], oldest
// first. Two values stand on each other, the first below. hint: the element
// that says the text of the day pointed at.
(function () {
  'use strict';

  function dayName(day) {
    return new Date(day * 1000).toLocaleDateString([], { month: 'short', day: 'numeric', timeZone: 'UTC' });
  }

  function render(days, options) {
    var part = document.createDocumentFragment(), hint = options.hint;
    var total = function (d) { return d.values.reduce(function (s, v) { return s + v; }, 0); };
    var peak = Math.max.apply(null, days.map(total).concat(0));
    var bars = document.createElement('div');
    bars.className = 'net-bars';
    bars.setAttribute('role', 'group');
    bars.setAttribute('aria-label', options.label);
    days.forEach(function (d) {
      var bar = document.createElement('button');
      bar.className = 'net-bar';
      bar.type = 'button';
      bar.setAttribute('aria-label', d.text);
      d.values.slice().reverse().forEach(function (value, i) {
        var lowest = i === d.values.length - 1;
        if (!value && !lowest) return;
        var fill = document.createElement('i');
        if (!lowest) fill.className = 'second';
        fill.style.height = (peak ? Math.max(2, 100 * value / peak) : 2) + '%';
        bar.appendChild(fill);
      });
      ['mouseenter', 'focus', 'click'].forEach(function (on) {
        bar.addEventListener(on, function () { hint.textContent = d.text; });
      });
      bar.addEventListener('blur', function () { hint.textContent = ''; });
      bars.appendChild(bar);
    });
    bars.addEventListener('mouseleave', function () { hint.textContent = ''; });
    part.appendChild(bars);
    var axis = document.createElement('div');
    axis.className = 'net-axis';
    [days.length > 1 ? dayName(days[0].day) : '', 'Today'].forEach(function (text) {
      var end = document.createElement('span');
      end.textContent = text;
      axis.appendChild(end);
    });
    part.appendChild(axis);
    return part;
  }

  window.AutonomyDayBars = { render: render, dayName: dayName };
})();
