/* A page that a session writes, shown inside the front page: the newest version of one design, in a frame that can't act for the person who looks at it.
 *
 *   var f = AutoFrame.open(place, {design, machine, state, went, failed, room, lands, pull});  f.close();  f.room(room);  f.control(up, height);
 *   var w = AutoFrame.watch({design, machine}, function (state, revision) {});  w.close();      its state alone, nothing opened
 *
 * - The frame is sandboxed with allow-scripts and nothing else: no origin of its own, so no cookies, no storage, nothing of this page. Its own policy
 *   stands first in the document and allows no request at all, so what is written in it can't leave it either.
 * - It gets its state by message, {type: 'auto:state', state}, our fonts likewise, and asks for a link by message, {type: 'auto:open', href}. Only pages of this
 *   dashboard open, only on a tap, and it is this page that opens them (*went*, else the whole window).
 * - A new version with the same page and another state is only told the state; another page is put in its place once it has loaded.
 *   Where they were in it goes along: what the page before has written into its own window.name ('auto:...') is the new one's name as it starts.
 *   *state* hears each state that shows, *failed* that nothing could be shown at all.
 * - *room*, {left, width, feet}: where the flame of the app stands on the page, for the title beside it. The page has it as --auto-left, --auto-width and
 *   --auto-feet (from its top). One that doesn't name --auto-feet knows nothing of it: it begins below the flame.
 *   *lands*: when the flame comes to rest there. Until then <html> has the class auto-lands, for a title that is only said then.
 * - *tell*(message): handed to the page that stands there, and again to each one put in its place.
 * - *pull*(what, d), only where it is given: a finger of theirs that comes up from the lowest 78 points, while the control there is away (control.js):
 *   'begin', 'move' with how far it is up, 'end' or 'cancel'. A tap there, and a finger that goes another way, stay with the page. *control* tells the
 *   frame whether it is there and how high it stands; the page has that as --auto-control, for its last lines.
 * - *page*, {revision, machine}: one version of a design for good, never a newer one. *draw*(fixture) says what it is to show of it; *anew*(now) asks that
 *   again. Then nothing changes under them: while *hold*() is true (they speak, a finger is down, they have just typed) it waits, and only the newest counts.
 * - *places*(at, height, stands): where the elements with a data-place stand, {place: {left, top, right, bottom}}, each time that changes; *stands*: the newest words are there, whole; the ones that are new
 *   come one by one. *mark*({pick, glow}): the place they mean, and places to point at. Only with *places*.
 *
 * The rule that holds for good: nothing is ever approved, signed in to, shown as a key or trusted inside this frame, and it never lies over what is.
 */
(function () {
  'use strict';
  var SANDBOX = 'allow-scripts', OURS = /\/static\/plugins\/summary\/page\/fonts\/[\w-]+\.woff2/, NOTHING = "camera 'none'; microphone 'none'; geolocation 'none'; display-capture 'none'; clipboard-read 'none'", files = {}, AGAIN = 5000;      // asked for again after this long, while they look
  var POLICY = "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; img-src data:; form-action 'none'; base-uri 'none'";
  var PAGES = /^\/(session|design|present|graph|bead|mission|tasks)\/[\w@.:~-]+(\/[\w@.:~-]+)*$/, CARD = /^\/summary\?card=[\w@.:~%-]+$/;

  /* A frame's name is a name in this window as well: only one that nothing here can have. */
  var NAME = /^auto:[\w:.,-]{0,100}$/;

  /* The address a frame may ask for, or '': a page of this dashboard or one card of the front page, never an API, a file or another site. */
  function page(href) {
    var u; if (typeof href !== 'string' || !/^\/[^\/\\]/.test(href)) return '';
    try { u = new URL(href, location.origin); } catch (e) { return ''; }
    return u.origin === location.origin && (PAGES.test(u.pathname) || CARD.test(u.pathname + u.search + u.hash)) ? u.pathname + u.search + u.hash : '';
  }
  /* Its policy lets it load no font, so the ones of ours that it names are read here and handed in, as bytes: [{family, weight, style, path}]. */
  function fonts(html) {
    return (html.match(/@font-face\s*\{[^}]*\}/g) || []).map(function (rule) {
      function of(name) { var m = rule.match(new RegExp('font-' + name + '\\s*:\\s*([^;}]+)')); return m ? m[1].trim() : ''; }
      return { path: (rule.match(OURS) || [''])[0], family: of('family').replace(/["']/g, ''), weight: of('weight') || 'normal', style: of('style') || 'normal' };
    }).filter(function (x) { return x.path && x.family; });
  }
  function bytes(path) {
    return files[path] = files[path] || fetch(path).then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.arrayBuffer(); }).catch(function () { delete files[path]; return null; });
  }
  function letter(f, html) {
    fonts(html).forEach(function (x) { bytes(x.path).then(function (b) { if (b && f.contentWindow) f.contentWindow.postMessage({ type: 'auto:font', family: x.family, weight: x.weight, style: x.style, data: b }, '*'); }); });
  }
  /* Ours, before anything of the page's own, and gone from the document before that runs: it takes our fonts, and tells of each tap of a person's
     own with a key that only this page and it know. The browser's word for "somebody has just tapped" isn't enough: a tap on this page would count
     for the frame as well. */
  var OWN = "(function(p,key,room,lands){var h=document.documentElement;document.currentScript.remove();" +
    "function stands(r){['left','width','feet'].forEach(function(n){if(r)h.style.setProperty('--auto-'+n,+r[n]+'px');else h.style.removeProperty('--auto-'+n)})}stands(room);" +
    "if(lands){h.classList.add('auto-lands');addEventListener('load',function(){setTimeout(function(){h.classList.remove('auto-lands')},Math.max(0,lands-Date.now()))})}" +
    "addEventListener('click',function(e){if(e.isTrusted)p.postMessage({type:'auto:tap',key:key},'*')},true);" +
    "addEventListener('message',function(e){var d=e.data;if(e.source===p&&d&&d.type==='auto:room'){e.stopImmediatePropagation();stands(d.room);return}if(e.source!==p||!d||d.type!=='auto:font'&&d.type!=='auto:name')return;e.stopImmediatePropagation();" +
    "if(d.type==='auto:name'){p.postMessage({type:'auto:name',name:String(window.name)},'*');return}" +
    "new FontFace(d.family,d.data,{weight:d.weight,style:d.style}).load().then(function(f){document.fonts.add(f)},function(){})})})";
  /* Only with *pull*. Whether it is ours is settled at the finger's first movement; before that nothing is held back, and while the control is there
     nobody listens. What it uses is taken before anything of the page's own runs, which could put its own in the place. A listener that may hold the
     page back has to stand before the finger comes: one put there at its touch is too late for Safari. */
  var FINGER = "(function(p,key){var S=78,g=null,on=false,id=1,h=document.documentElement,A=addEventListener,R=removeEventListener,P=PointerEvent;" +
    "function tell(w,d){p.postMessage({type:'auto:pull',key:key,what:w,d:d||0},'*')}" +
    "function begin(e){if(g&&g.on)tell('cancel');g=null;var t=e.touches[0];if(!e.isTrusted||e.touches.length>1||t.clientY<innerHeight-S)return;g={x:t.clientX,y:t.clientY,e:e.target}}" +
    "function move(e){if(!g||!e.isTrusted)return;var t=e.touches[0],up=g.y-t.clientY,x=Math.abs(t.clientX-g.x);if(!g.on){if(Math.max(Math.abs(up),x)<4)return;" +
    "if(up<=0||x>up*.7||!e.cancelable){g=null;return}g.on=true;try{g.e.dispatchEvent(new P('pointercancel',{bubbles:true,pointerId:id}))}catch(z){}tell('begin')}" +
    "e.preventDefault();e.stopImmediatePropagation();tell('move',up)}" +
    "function end(e){if(!g)return;var o=g;g=null;if(!o.on)return;e.stopImmediatePropagation();tell(e.type==='touchend'?'end':'cancel')}" +
    "function point(e){id=e.pointerId}" +
    "function listen(v){if(v===on)return;on=v;if(!v){if(g&&g.on)tell('cancel');g=null}var f=v?A:R;f('pointerdown',point,true);f('touchstart',begin,{capture:true,passive:true});" +
    "f('touchmove',move,{capture:true,passive:false});f('touchend',end,true);f('touchcancel',end,true)}" +
    "addEventListener('message',function(e){var d=e.data;if(e.source!==p||!d||d.type!=='auto:control')return;e.stopImmediatePropagation();h.style.setProperty('--auto-control',+d.height+'px');listen(!d.up)})})";
  /* Only with *places*: which named places there are, and new words that come one by one, the ones they replace struck through before they go. It looks
     at the elements as the page's own script left them, and leaves plain text behind. */
  var PLACES = "(function(p,key){var W='data-place',T=[],D=document,seq=0,moves=0,last='',mark={},calm=matchMedia('(prefers-reduced-motion: reduce)').matches,run=[];" +
    "var st=D.createElement('style');st.textContent='[data-auto-on]{border-radius:6px;background:rgba(125,116,255,.18);box-shadow:0 0 0 4px rgba(125,116,255,.18),0 0 0 5.5px rgba(125,116,255,.75)}[data-auto-on=glow]{background:rgba(125,116,255,.26);box-shadow:0 0 0 4px rgba(125,116,255,.26)}[data-place]{transition:background .5s,box-shadow .5s}w-x{text-decoration:line-through;transition:opacity .25s}w-n{opacity:0;transition:opacity .25s}';D.documentElement.appendChild(st);" +
    "function all(){var o=Object.create(null),n=0;[].forEach.call(D.querySelectorAll('['+W+']'),function(e){var k=e.getAttribute(W);if(k&&!o[k]&&n++<60)o[k]=e});return o}" +
    "function tell(){var o=all(),at={},h=0,s;Object.keys(o).forEach(function(k){var r=o[k].getBoundingClientRect();at[k]={left:r.left+scrollX,top:r.top+scrollY,right:r.right+scrollX,bottom:r.bottom+scrollY}});" +
    "if(D.body)[].forEach.call(D.body.querySelectorAll('*'),function(e){if(!/^(SCRIPT|STYLE)$/.test(e.tagName))h=Math.max(h,e.getBoundingClientRect().bottom+scrollY)});" +
    "s=JSON.stringify([at,Math.ceil(h),seq,!moves]);if(s===last)return;last=s;p.postMessage({type:'auto:places',key:key,at:at,height:Math.ceil(h),seq:seq,still:!moves},'*')}" +
    "function show(){var o=all();Object.keys(o).forEach(function(k){var g=(mark.glow||[]).indexOf(k)>=0?'glow':mark.pick===k?'pick':'';if(g)o[k].setAttribute('data-auto-on',g);else o[k].removeAttribute('data-auto-on')})}" +
    "function later(f,ms){T.push(setTimeout(f,ms))}" +
    "function stop(){T.forEach(clearTimeout);T=[];moves=0;run.forEach(function(r){if(r.e.querySelector('w-x,w-n'))r.e.textContent=r.t});run=[]}" +
    "function words(t){return t.match(/\\S+\\s*/g)||[]}" +
    "function diff(a,b){var L=[],i,j,o=[];for(i=a.length;i>=0;i--){L[i]=[];for(j=b.length;j>=0;j--)L[i][j]=i===a.length||j===b.length?0:a[i].trim()===b[j].trim()?1+L[i+1][j+1]:Math.max(L[i+1][j],L[i][j+1])}" +
    "for(i=j=0;i<a.length||j<b.length;)if(i<a.length&&j<b.length&&a[i].trim()===b[j].trim()){o.push(['',b[j]]);i++;j++}else if(i<a.length&&(j>=b.length||L[i+1][j]>=L[i][j+1]))o.push(['w-x',a[i++]]);else o.push(['w-n',b[j++]]);return o}" +
    "function bring(e,a,b){var A=words(a),B=words(b),x=[],n=[],pace=Math.min(90,1200/Math.max(1,B.length));if(e.children.length||A.length>120||B.length>120)return;run.push({e:e,t:b});moves++;e.textContent='';diff(A,B).forEach(function(w){var s=w[0]?D.createElement(w[0]):D.createTextNode(w[1]);if(w[0]){s.textContent=w[1];(w[0]==='w-x'?x:n).push(s)}e.appendChild(s)});" +
    "later(function(){x.forEach(function(s){s.style.opacity=.2})},350);later(function(){x.forEach(function(s){s.remove()});tell();n.forEach(function(s,i){later(function(){s.style.opacity=1},i*pace)});later(function(){e.textContent=b;moves--;tell()},n.length*pace+300)},650)}" +
    "addEventListener('message',function(e){var d=e.data;if(e.source!==p||!d)return;if(d.type==='auto:mark'){e.stopImmediatePropagation();mark=d.mark||{};show();return}if(d.type!=='auto:state')return;" +
    "stop();seq=-1;var o=all(),was=Object.create(null);Object.keys(o).forEach(function(k){was[k]=o[k].textContent});setTimeout(function(){var o=all();if(!calm&&d.how==='words')Object.keys(o).forEach(function(k){var t=o[k].textContent;if(k in was&&was[k]!==t)bring(o[k],was[k],t)});seq=d.seq;show();tell()},0)});" +
    "addEventListener('load',function(){tell();show();if(window.ResizeObserver)new ResizeObserver(tell).observe(D.body)});addEventListener('resize',tell);if(D.fonts)D.fonts.addEventListener('loadingdone',tell)})";
  function secret() { return [].map.call(crypto.getRandomValues(new Uint32Array(4)), function (n) { return n.toString(36); }).join('-'); }
  /* The policy and the state stand before anything of the page's own. */
  function whole(html, state, key, room, lands, pull, places) {
    return '<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="' + POLICY + '"><script>' + OWN + '(parent,"' + key + '",' + JSON.stringify(room || null) + ',' + (+lands || 0) + ');' + (pull ? FINGER + '(parent,"' + key + '");' : '') + (places ? PLACES + '(parent,"' + key + '");' : '') + 'window.FIXTURE=' +
      JSON.stringify(state).replace(/</g, '\\u003c') + '<\/script>' + html;
  }

  /* The newest version of a design, now and each time there is another: got({html, state, revision}); failed(why) when it can't be read.
     *often*: it is asked for every few seconds as well, for a version made on another computer that doesn't pass the word on. */
  function follow(o, got, failed, often) {
    var topic = 'design:' + o.design, es = window.SUMMARY_EVENTS, turn = 0, closed = false, again = 0;
    function load() {
      var n = ++turn; clearTimeout(again); if (closed) return;
      fetch('/api/design/' + encodeURIComponent(o.design) + '/full' + (o.machine ? '?_machine=' + encodeURIComponent(o.machine) : ''), { credentials: 'same-origin' }).then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status); return r.json();
      }).then(function (d) {
        var l = d.variants || [], h = l.length ? l[l.length - 1].html : '', s = JSON.parse(d.fixture || '{}');
        if (d.design_id !== o.design || !h || !s || typeof s !== 'object') throw new Error('not that design');
        if (closed || n !== turn) return; if (often) again = setTimeout(back, AGAIN); got({ html: h, state: s, revision: d.id });
      }).catch(function (e) { if (closed || n !== turn) return; again = setTimeout(back, AGAIN); if (failed) failed(e); });
    }
    function back() { if (!document.hidden) load(); }
    document.addEventListener('visibilitychange', back);
    if (es) { es.addEventListener(topic, load); es.addEventListener('open', load); }          // the stream was away: something may have been missed
    load();
    return { close: function () { closed = true; clearTimeout(again); document.removeEventListener('visibilitychange', back); if (es) { es.removeEventListener(topic, load); es.removeEventListener('open', load); } } };
  }
  /* One version of a design, once; asked for again until it is there. Read once it stays for as long as this page is open. */
  var read = {};
  function one(o, got, failed) {
    var closed = false, again = 0, at = o.machine + '/' + o.revision;
    function load() {
      if (closed) return; if (read[at]) { got(read[at]); return; }
      fetch('/api/design/' + encodeURIComponent(o.revision) + '/full' + (o.machine ? '?_machine=' + encodeURIComponent(o.machine) : ''), { credentials: 'same-origin' }).then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status); return r.json();
      }).then(function (d) {
        var l = d.variants || [], h = l.length ? l[l.length - 1].html : '', s = JSON.parse(d.fixture || '{}');
        if (d.id !== o.revision || !h || !s || typeof s !== 'object') throw new Error('not that version');
        read[at] = { html: h, state: s, revision: d.id }; if (!closed) got(read[at]);
      }).catch(function (e) { if (closed) return; again = setTimeout(load, AGAIN); if (failed) failed(e); });
    }
    load(); return { close: function () { closed = true; clearTimeout(again); } };
  }
  /* Its state alone, without a frame: got(state, revision), for each new version. */
  function watch(o, got) {
    var told = ''; return follow(o, function (d) { if (d.revision !== told) { told = d.revision; got(d.state, d.revision); } });
  }

  /* what a frame says of its places: names and numbers, nothing else */
  function boxes(at) {
    var out = {}; Object.keys(at && typeof at === 'object' ? at : {}).slice(0, 60).forEach(function (k) { var r = at[k]; if (/^[\w.-]{1,80}$/.test(k) && r) out[k] = { left: +r.left || 0, top: +r.top || 0, right: +r.right || 0, bottom: +r.bottom || 0 }; });
    return out;
  }

  function open(place, o) {
    var frame = null, coming = null, html = null, state = null, told = '', tapped = 0, closed = false, name = '', asked = 0, room = o.room || null, lands = o.lands || 0, finger = 0, there = { up: true, height: 0 }, fixture = null, waits = 0, marks = null, extra = null, how = '', seq = 0;
    function knows(f) { return f._html.indexOf('--auto-feet') > 0; }
    function below(f) { var y = room && !knows(f) ? room.feet : 0; f.style.top = y + 'px'; f.style.height = 'calc(100% - ' + y + 'px)'; }
    function stands(f) { below(f); f._room = room; if (knows(f)) f.contentWindow.postMessage({ type: 'auto:room', room: room }, '*'); }
    /* the finger inside, in numbers only, and forgotten when nothing more comes of it: it left the window, or another page took this one's place */
    function lost() { if (!finger) return; clearTimeout(finger); finger = 0; o.pull('cancel', 0); }
    function pulled(what, d) {
      if (what === 'begin') lost(); else if (!finger) return;
      if (what !== 'begin' && what !== 'move' && what !== 'end') { lost(); return; }
      clearTimeout(finger); finger = what === 'end' ? 0 : setTimeout(lost, 4000);
      o.pull(what, Math.max(0, Math.min(place.clientHeight, +d || 0)));
    }
    function stand(f) { if (o.pull && f) f.contentWindow.postMessage({ type: 'auto:control', up: there.up, height: there.height }, '*'); }
    function drop(f) { if (f && f === frame) lost(); if (f) f.remove(); }
    function shows() { var s = JSON.stringify(state); if (s === told) return; told = s; if (o.state) o.state(JSON.parse(s)); }
    function tell() { frame.contentWindow.postMessage(o.places ? { type: 'auto:state', state: state, how: how, seq: ++seq } : { type: 'auto:state', state: state }, '*'); shows(); }       // a frame without an origin has no other address
    /* the page that stands there is asked for its name first; one that doesn't answer holds nothing up */
    function next() { if (!frame) { draw(); return; } clearTimeout(asked); asked = setTimeout(draw, 200); frame.contentWindow.postMessage({ type: 'auto:name' }, '*'); }
    function draw() {
      clearTimeout(asked); asked = 0; if (closed) return;
      var f = document.createElement('iframe'), was = state; drop(coming); coming = f; f._key = secret();
      if (name) f.name = name; f.setAttribute('sandbox', SANDBOX); f.setAttribute('referrerpolicy', 'no-referrer'); f.setAttribute('allow', NOTHING); f.setAttribute('title', o.title || 'Auto');
      f.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;border:0;visibility:hidden'; f._html = html; below(f); f._room = room; f.srcdoc = whole(html, state, f._key, knows(f) ? room : null, lands, !!o.pull, !!o.places); lands = 0;
      f.onload = function () {
        f.onload = null; if (closed || coming !== f) return; drop(frame); frame = f; coming = null; seq = 0; f.style.visibility = ''; letter(f, html); if (f._room !== room) stands(f); stand(f); if (marks) mark(marks); if (extra) say(extra);
        if (state !== was) tell(); else shows();                         // it changed while this was loading
      };
      place.appendChild(f);
    }
    function say(m) { if (frame) frame.contentWindow.postMessage(m, '*'); }
    function mark(m) { marks = m; if (o.places && frame) frame.contentWindow.postMessage({ type: 'auto:mark', mark: m }, '*'); }
    function anew(now, as) {
      clearTimeout(waits); waits = 0; if (closed || !fixture) return;
      if (!now && o.hold && o.hold()) { waits = setTimeout(function () { anew(false, as); }, 150); return; }
      state = o.draw(JSON.parse(fixture)); how = as || ''; if (frame && !coming) tell();
    }
    var feed = o.page ? one(o.page, function (d) { fixture = JSON.stringify(d.state); state = o.draw(JSON.parse(fixture)); html = d.html; draw(); }, function (e) { if (html === null && o.failed) o.failed(e); }) : follow(o, function (d) {
      var other = JSON.stringify(d.state) !== JSON.stringify(state); if (other) state = d.state;
      if (d.html === html) { if (other && frame && !coming) tell(); return; }
      html = d.html; next();
    }, function (e) { if (html === null && o.failed) o.failed(e); }, true);
    function heard(e) {
      var d = e.data, to; if (!frame || e.source !== frame.contentWindow || e.origin !== 'null' || !d) return;
      if (d.type === 'auto:tap' && d.key === frame._key) tapped = Date.now();
      if (d.type === 'auto:pull') { if (o.pull && d.key === frame._key) pulled(d.what, d.d); return; }
      if (d.type === 'auto:places') { if (o.places && d.key === frame._key) o.places(boxes(d.at), Math.max(0, Math.min(20000, +d.height || 0)), !coming && d.still === true && d.seq === seq); return; }
      if (d.type === 'auto:name') { if (asked) { name = NAME.test(d.name) ? d.name : ''; draw(); } return; }
      if (d.type !== 'auto:open' || Date.now() - tapped > 1000) return; tapped = 0;         // one link for one tap
      to = page(d.href); if (!to) return; if (o.went) o.went(to); else window.top.location.href = to;
    }
    addEventListener('message', heard);
    return { anew: anew, mark: mark, tell: function (m) { extra = m; say(m); }, control: function (up, height) { there = { up: !!up, height: Math.max(0, +height || 0) }; if (there.up && finger) { clearTimeout(finger); finger = 0; } stand(frame); }, room: function (r) { if (JSON.stringify(r) === JSON.stringify(room)) return; room = r; if (frame) stands(frame); }, close: function () { closed = true; clearTimeout(asked); clearTimeout(waits); clearTimeout(finger); finger = 0; feed.close(); removeEventListener('message', heard); drop(frame); drop(coming); frame = coming = null; } };
  }
  window.AutoFrame = { open: open, watch: watch, page: page };
})();
