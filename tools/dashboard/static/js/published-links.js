// Approved Design Studio revision 594c1737-5e8b-434c-ab09-84f31d8ea497.
// The DOM below is the approved artifact materialized as a production screen;
// only its fixture arrays were replaced by the API-backed view state here.
(function () {
  'use strict';
  var api = window.AutonomyOrgSettings;
  if (!api) return;
  var lastCount = 0;

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (c) {
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }
  function icon(kind) {
    if (kind === 'refresh') return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a8 8 0 1 1-2.34-5.66"/><path d="M20 4v5h-5"/></svg>';
    if (kind === 'share') return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V3M7 8l5-5 5 5"/><path d="M5 12v8h14v-8"/></svg>';
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 5h5v5M19 5l-9 9"/><path d="M19 13v6H5V5h6"/></svg>';
  }
  function request(url, options) {
    options = options || {};
    options.headers = Object.assign({'Accept':'application/json'}, options.headers || {});
    return fetch(url, options).then(function (res) {
      if (res.status === 204) return null;
      return res.json().catch(function () { return {}; }).then(function (body) {
        if (!res.ok) { var err = new Error(body.error || ('HTTP ' + res.status)); err.detail = body.detail || ''; throw err; }
        return body;
      });
    });
  }
  function relativeExpiry(seconds) {
    if (seconds == null) return '';
    var left = seconds * 1000 - Date.now();
    if (left <= 0) return 'Expired';
    var hours = Math.ceil(left / 3600000);
    return hours < 48 ? 'Expires in ' + hours + ' hour' + (hours === 1 ? '' : 's')
      : 'Expires in ' + Math.ceil(hours / 24) + ' days';
  }
  function shareUrl(title, url, button) {
    if (navigator.share) return navigator.share({title:title, url:url}).catch(function (e) {
      if (!e || e.name !== 'AbortError') throw e;
    });
    return navigator.clipboard.writeText(url).then(function () {
      button.classList.add('copied');
      setTimeout(function () { button.classList.remove('copied'); }, 1600);
    });
  }

  // Per-row status probes (auto-q5xni). The list renders instantly from the
  // read model, then each row is asked GET /service-targets/{id}/status with
  // bounded concurrency and a per-probe timeout, and the answer is written
  // into the row in place. No row says Live until its public HEAD passed.
  var PROBE_CONCURRENCY = 3, PROBE_TIMEOUT_MS = 20000;
  function fetchWithTimeout(url, options, ms) {
    var controller = typeof AbortController === 'function' ? new AbortController() : null;
    options = options || {};
    if (controller) options.signal = controller.signal;
    var timer = controller ? setTimeout(function () { controller.abort(); }, ms) : null;
    return request(url, options).then(function (body) { if (timer) clearTimeout(timer); return body; }, function (e) {
      if (timer) clearTimeout(timer);
      if (e && e.name === 'AbortError') { var err = new Error('timeout'); err.detail = 'No answer within ' + Math.round(ms / 1000) + ' seconds.'; throw err; }
      throw e;
    });
  }

  function Controller(slug, root, data) {
    this.slug = slug; this.root = root; this.open = null; this.error = ''; this.errorDetail = '';
    this.tab = 'services'; this.shareType = 'note';
    this.domainFilter = ''; this.zoneStatus = null; this.zoneDraft = '';
    this.status = {}; this.probing = 0; this.probeQueue = [];
    this.absorb(data);
  }
  Controller.prototype.absorb = function (data) {
    this.services = data.services || [];
    var known = {}, self = this;
    this.services.forEach(function (s) { known[s.reservation_id] = true; });
    Object.keys(this.status).forEach(function (id) { if (!known[id]) delete self.status[id]; });
    this.shares = (data.shares || []).filter(function (s) { return !s.expired; });
    this.serviceWarning = data.service_warning || '';
    this.zones = data.zones || [];
    this.personaDomain = data.persona_domain || '';
    this.orgUuid = data.org_uuid || '';
    this.authentication = data.authentication || {configured:false,default_access:'public'};
  };
  Controller.prototype.fail = function (e) {
    this.error = e && e.message ? e.message : String(e);
    this.errorDetail = e && e.detail ? e.detail : '';
    this.render();
  };
  // Publishing places: the persona apex first, then every claimed zone.
  Controller.prototype.domainOptions = function () {
    var options = [];
    if (this.personaDomain) options.push({value: '', label: this.personaDomain});
    this.zones.forEach(function (z) { options.push({value: z.zone, label: z.zone}); });
    return options;
  };
  // One set of records: the delegation's NS names carry the organization id
  // (<org>.ns1/ns2.auto.network), so the same records both hand the name to
  // Autonomy and bind it to this organization — no separate TXT. Without the
  // id (not registered yet, or not readable now) there are none to copy: what
  // somebody enters at their provider has to be true.
  Controller.prototype.zoneRecords = function (zone) {
    zone = (zone || 'autonomy.example.com').toLowerCase();
    var parent = zone.indexOf('.') >= 0 ? zone.slice(zone.indexOf('.') + 1) : 'example.com';
    var org = this.orgUuid;
    return {
      zone: zone, parent: parent,
      delegation: !org ? [] : [{name: zone, type: 'NS', value: org + '.ns1.auto.network'}, {name: zone, type: 'NS', value: org + '.ns2.auto.network'}]
    };
  };
  Controller.prototype.delegationHtml = function (rec) {
    if (!rec.delegation.length) {
      return '<p class="pl-step-text">' + (this.registered
        ? 'The records can\u2019t be shown right now. Try again in a minute.'
        : 'Press Verify to get the two records for your DNS provider.') + '</p>';
    }
    return '<p class="pl-step-text">Tell your DNS provider that Autonomy answers for <b data-role="zone">'+esc(rec.zone)+'</b>: in the zone for <b data-role="parent">'+esc(rec.parent)+'</b>, add these two NS records. The name servers carry your organization id, so the same records also prove the name is yours; no other record is needed. Nothing else under <span data-role="zone">'+esc(rec.zone)+'</span> will resolve from your provider after this, which is why a dedicated subdomain is used.</p>' + recordRows(rec.delegation);
  };
  // The registry's refusal, in words a DNS-provider user can act on.
  Controller.prototype.zoneReason = function (e) {
    var code = e && e.message || '', detail = e && e.detail || '';
    if (code === 'zone_unverified') {
      if (/does not delegate/.test(detail)) return 'Your DNS provider is not pointing this name at the two Autonomy name servers yet, or points it at other servers too. DNS changes can take a few minutes to appear; try again shortly.';
      if (/lookup failed/.test(detail)) return 'The name could not be looked up yet. Check the spelling and try again in a minute.';
      return 'Not verified yet: ' + detail;
    }
    if (code === 'zone_owned_elsewhere') return 'This domain is already connected to another organization.';
    if (code === 'zone_invalid') return detail || 'That is not a valid domain name.';
    if (code === 'serving_unavailable') return 'This dashboard is not connected to the network right now, so the domain cannot be verified.';
    if (code === 'zone_in_use') return 'Stop the services published under this domain first.';
    return detail ? code + ': ' + detail : code;
  };
  function copyButtons(within) {
    within.querySelectorAll('[data-copy]').forEach(function (b) {
      b.onclick=function(e){e.stopPropagation();navigator.clipboard.writeText(b.dataset.copy).then(function(){b.textContent='Copied';setTimeout(function(){b.textContent='Copy';},1400);});};
    });
  }
  function recordRows(records) {
    return records.map(function (r) {
      return '<div class="pl-record"><div class="pl-record-cell"><span class="pl-record-k">Name</span><code>'+esc(r.name)+'</code></div><div class="pl-record-cell pl-record-type"><span class="pl-record-k">Type</span><code>'+esc(r.type)+'</code></div><div class="pl-record-cell"><span class="pl-record-k">Value</span><code>'+esc(r.value)+'</code><button class="pl-copy" data-copy="'+esc(r.value)+'" aria-label="Copy value">Copy</button></div></div>';
    }).join('');
  }
  Controller.prototype.render = function () {
    var self = this;
    lastCount = this.services.length + this.shares.length;
    var count = this.services.length;
    var shareTypes = [['note','Notes'],['design','Designs'],['present','Presents'],['mission','Missions']];
    var body = '<p class="pl-intro">Services and shared artifacts published by this organization.</p>' +
      (this.error ? '<p class="pl-error">'+esc(this.error)+(this.errorDetail?' <span style="color:#9ca3af">— '+esc(this.errorDetail)+'</span>':'')+'</p>' : '') +
      '<div class="pl-tabs" role="tablist"><button data-tab="services" class="'+(this.tab==='services'?'on':'')+'">Services <sup class="pl-tabcount">'+count+'</sup></button><button data-tab="shares" class="'+(this.tab==='shares'?'on':'')+'">Shares <sup class="pl-tabcount">'+this.shares.length+'</sup></button></div>';
    if (this.tab === 'services') {
      body += '<div data-panel="services">';
      if (this.serviceWarning && this.services.length) body += '<div class="pl-notice"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5h.01"/></svg><span>'+esc(this.serviceWarning)+'</span></div>';
      var shownServices = this.domainFilter ? this.services.filter(function (s) { return s.zone === self.domainFilter; }) : this.services;
      if (this.domainFilter) body += '<div class="pl-filter">Showing services under <b>'+esc(this.domainFilter)+'</b> <button data-action="clear-filter">Show all</button></div>';
      shownServices.forEach(function (service) { body += self.serviceCard(service); });
      if (!this.services.length) body += '<article class="pl-empty"><div class="pl-empty-title">No Services published</div><p>Instantly publish any local service to the Internet by simply asking your agent. All connections are end-to-end encrypted directly to your machine. You have no Services currently published.</p></article>';
      body += this.zonesPanel();
      body += this.authPanel();
      body += '</div>';
    } else {
      body += '<div class="pl-share-tabs" role="tablist">';
      shareTypes.forEach(function (pair) {
        var count = self.shares.filter(function (s) { return s.type === pair[0]; }).length;
        body += '<button data-share-tab="'+pair[0]+'" class="'+(self.shareType===pair[0]?'on':'')+'">'+pair[1]+' <sup>'+count+'</sup></button>';
      });
      body += '</div>';
      var shown = this.shares.filter(function (s) { return s.type === self.shareType; });
      shown.forEach(function (share) { body += self.shareCard(share); });
      if (!shown.length) {
        var labels = {note:['Notes','Share a Graph Note with anyone using a secure link. You have no Notes currently published.'],design:['Designs','Share a Design Studio design for review or collaboration. You have no Designs currently published.'],present:['Presents','Share a presentation as a secure link for anyone you choose. You have no Presents currently published.'],mission:['Missions','Share a Mission Control view with collaborators or stakeholders. You have no Missions currently published.']};
        body += '<article class="pl-empty"><div class="pl-empty-title">No '+labels[this.shareType][0]+' published</div><p>'+labels[this.shareType][1]+'</p></article>';
      }
    }
    this.root.innerHTML = body;
    this.bind();
    if (this.tab === 'services') this.probeAll();
  };
  // The four-word vocabulary: Live, Down, Checking, Paused. Remote is a
  // location badge, not a state -- the public HEAD verifies a link served on
  // another machine exactly as it verifies a local one.
  Controller.prototype.statusFor = function (s) {
    if (s.state === 'paused') return {state: 'Paused'};
    return this.status[s.reservation_id] || {state: 'Checking'};
  };
  Controller.prototype.statusHtml = function (s) {
    var st = this.statusFor(s), word = st.state || 'Checking', cls = word.toLowerCase();
    var html = '<div class="pl-status-area" data-role="status">' + (s.remote ? '<span class="pl-remote" title="Served by another machine">Remote</span>' : '') +
      '<span class="pl-state ' + esc(cls) + '"><i class="pl-dot"></i>' + esc(word) + '</span></div>';
    return html;
  };
  Controller.prototype.healthHtml = function (s) {
    var st = this.statusFor(s);
    if (st.state !== 'Down') return '<div class="pl-health" data-role="health"></div>';
    // A Down local link names the failed stage; a remote link carries only
    // the public verdict, because its other stages live on another machine.
    var text = 'Down';
    if (!s.remote && st.failed_stage) text += ' at ' + st.failed_stage;
    if (st.detail) text += ' — ' + st.detail;
    return '<div class="pl-health down" data-role="health">' + esc(text) + '</div>';
  };
  Controller.prototype.applyStatus = function (s) {
    var card = this.root.querySelector('[data-service="' + s.reservation_id + '"]');
    if (!card) return;
    var area = card.querySelector('[data-role="status"]'), health = card.querySelector('[data-role="health"]');
    if (area) area.outerHTML = this.statusHtml(s);
    if (health) health.outerHTML = this.healthHtml(s);
    var button = card.querySelector('[data-action="refresh"]');
    if (button) { var busy = !!(this.status[s.reservation_id] || {}).refreshing; button.disabled = busy; button.classList.toggle('busy', busy); }
  };
  Controller.prototype.probeAll = function () {
    var self = this;
    this.services.forEach(function (s) {
      if (s.state === 'paused') return;
      var st = self.status[s.reservation_id];
      if (st && (st.fresh || st.refreshing)) return;
      if (self.probeQueue.indexOf(s.reservation_id) < 0) self.probeQueue.push(s.reservation_id);
    });
    this.drainProbes();
  };
  Controller.prototype.drainProbes = function () {
    var self = this;
    while (this.probing < PROBE_CONCURRENCY && this.probeQueue.length) {
      (function (id) {
        var s = self.services.find(function (x) { return x.reservation_id === id; });
        if (!s) return;
        self.probing += 1;
        fetchWithTimeout('/api/network/service-targets/' + encodeURIComponent(id) + '/status', {headers: {'X-Graph-Org': self.slug}}, PROBE_TIMEOUT_MS)
          .then(function (r) { self.status[id] = Object.assign({fresh: true}, r && r.status || {state: 'Down', detail: 'no status returned'}); },
                function (e) { self.status[id] = {state: 'Down', fresh: true, detail: e && e.detail ? e.detail : (e && e.message ? e.message : 'status unavailable')}; })
          .then(function () { self.probing -= 1; self.applyStatus(s); self.drainProbes(); });
      })(this.probeQueue.shift());
    }
  };
  Controller.prototype.refreshService = function (s) {
    var self = this, id = s.reservation_id;
    this.status[id] = {state: 'Checking', refreshing: true};
    this.applyStatus(s);
    return fetchWithTimeout('/api/network/service-targets/' + encodeURIComponent(id) + '/refresh', {method: 'POST', headers: {'X-Graph-Org': this.slug}}, 60000)
      .then(function (r) { self.status[id] = Object.assign({fresh: true}, r && r.status || {state: 'Down', detail: 'no status returned'}); },
            function (e) { self.status[id] = {state: 'Down', fresh: true, detail: e && e.detail ? e.detail : (e && e.message ? e.message : 'refresh failed')}; })
      .then(function () { self.applyStatus(s); });
  };
  Controller.prototype.zonesPanel = function () {
    var self = this, open = this.open === 'zone:add';
    var body = '<div class="pl-zones"><div class="pl-eyebrow" style="margin:18px 0 6px">Custom domains</div>';
    this.zones.forEach(function (z) {
      var confirm = self.open === 'zone-release:' + z.zone;
      var count = self.services.filter(function (s) { return s.zone === z.zone; }).length;
      body += '<article class="pl-card" data-zone="'+esc(z.zone)+'"><div class="pl-row"><span class="pl-state"><i class="pl-dot"></i>Verified</span><div class="pl-hosted" style="margin-top:0"><div class="pl-eyebrow">Services publish under</div><div class="pl-hostline"><span class="pl-host-app">*</span><span class="pl-host-dot">.</span><span class="pl-host-domain">'+esc(z.zone)+'</span></div></div><div class="pl-zone-meta"><button class="pl-link" data-action="filter">'+count+' service'+(count===1?'':'s')+'</button><span class="pl-zone-note">Any member of this organization can publish here.</span></div><div class="pl-footer pl-footer-end"><button class="pl-danger" data-action="release">Release</button></div></div>'+
        '<div class="pl-detail '+(confirm?'open':'')+'"><div class="pl-share-title">Release this domain?</div><p style="margin:5px 0 0;color:#9ca3af;font-size:12px">'+(count?'Stop the '+count+' service'+(count===1?'':'s')+' published under it first. ':'')+'Services can no longer be published under it until it is verified again. The records at your DNS provider are left in place.</p><div class="pl-formactions"><button class="pl-secondary" data-action="cancel">Cancel</button><button class="pl-danger" data-action="confirm-release">Release domain</button></div></div></article>';
    });
    var rec = this.zoneRecords(this.zoneDraft), preview = this.zoneDraft ? 'service.' + this.zoneDraft.toLowerCase() : 'service.autonomy.example.com';
    var st = this.zoneStatus, statusHtml = '';
    if (st && st.kind === 'busy') statusHtml = '<div class="pl-status busy">Verifying…</div>';
    else if (st && st.kind === 'error') statusHtml = '<div class="pl-status error">'+esc(st.text)+'</div>';
    else if (st && st.kind === 'ok') statusHtml = '<div class="pl-status ok">✓ Verified — '+esc(st.text)+' is connected to this organization.</div>';
    body += '<article class="pl-card" data-zone-add><div class="pl-row"><div class="pl-subtitle">Publish services directly under a subdomain you control, as <b>app.autonomy.yourdomain.com</b>.</div><div class="pl-footer" style="margin-top:10px"><button class="pl-secondary" data-action="zone-add">Add custom domain</button></div></div>'+
      '<div class="pl-detail '+(open?'open':'')+'">'+
        '<div class="pl-field"><label>Your domain</label><input data-field="zone" placeholder="autonomy.example.com" value="'+esc(this.zoneDraft||'')+'"><div class="pl-hint">A subdomain you control, for example autonomy.example.com. Support for a whole domain such as example.com is coming.</div><div class="pl-hint" data-role="preview">Services you publish here will appear as <b>'+esc(preview)+'</b>.</div></div>'+
        '<div class="pl-step"><div class="pl-step-title">Name server delegation</div><div data-role="delegation">'+this.delegationHtml(rec)+'</div></div>'+
        '<div data-role="status">'+statusHtml+'</div>'+
        '<div class="pl-formactions"><button class="pl-secondary" data-action="cancel">Cancel</button><button class="pl-primary" data-action="zone-claim">Verify</button></div></div></article></div>';
    return body;
  };
  Controller.prototype.serviceCard = function (s) {
    var host = String(s.origin || '').replace(/^https:\/\//,'');
    var app = s.app_label, domain = s.zone || s.persona_label, root = s.zone ? '' : '.serve.auto.network';
    var short = host.length <= 38; var detail = this.open === 'rename:'+s.reservation_id ? 'rename' : (this.open === 'stop:'+s.reservation_id ? 'stop' : '');
    var options = this.domainOptions(), current = s.zone || '';
    if (!options.some(function (o) { return o.value === current; })) options.unshift({value: current, label: domain + root});
    var select = options.map(function (o) { return '<option value="'+esc(o.value)+'" '+(o.value===current?'selected':'')+'>'+esc(o.label)+'</option>'; }).join('');
    var busy = !!(this.status[s.reservation_id] || {}).refreshing;
    // Refresh re-establishes the path from the machine that serves the link,
    // so it is offered only where that machine is this one and the link is
    // not paused (resume first).
    var refresh = (!s.remote && s.state !== 'paused') ? '<button class="pl-icon pl-refresh '+(busy?'busy':'')+'" data-action="refresh" '+(busy?'disabled':'')+' aria-label="Refresh service" title="Re-establish and verify the public link from this machine">'+icon('refresh')+'</button>' : '';
    var addressEditor='<div class="pl-address-editor"><div class="pl-field"><label>Service hostname</label><input data-field="app" value="'+esc(s.app_label)+'"></div><div class="pl-field" style="margin-top:10px"><label>Publish under</label><select data-field="domain">'+select+'</select></div><p style="margin:8px 0 0;color:#fbbf24;font-size:11px">Changing either field creates a new public address. The current address stops after the new one is live.</p><div class="pl-formactions"><button class="pl-secondary" data-action="cancel">Cancel</button><button class="pl-primary" data-action="save">Save address</button></div></div>';
    return '<article class="pl-card" data-service="'+esc(s.reservation_id)+'"><div class="pl-row">'+this.statusHtml(s)+'<div class="pl-session"><div class="pl-eyebrow">Hosted by</div><div class="pl-session-title">'+esc(s.session_title)+'</div><div class="pl-terminal">'+esc(s.target ? (s.target.kind==='dashboard' ? 'dashboard · port '+s.target.port : s.target.session_id) : 'Target unavailable')+'</div>'+(s.publisher?'<div class="pl-publisher">Published by <b>'+esc(s.publisher.display_name)+'</b>'+(s.session_local===false?' · on another member\'s machine':'')+'</div>':'')+'</div><div class="pl-hosted"><div class="pl-section-heading"><div class="pl-eyebrow">Hosted at</div><button class="pl-access-edit" data-action="rename" aria-label="Edit hosted address" title="Edit hosted address"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m16 3 5 5-12 12-6 1 1-6Z"/><path d="m14 5 5 5"/></svg></button></div>'+(detail==='rename'?addressEditor:'<div class="pl-hostline"><span class="pl-host-app">'+esc(app)+'</span><span class="pl-host-dot">.</span><span class="pl-host-domain">'+esc(domain)+'</span>'+(root?'<span class="pl-host-root '+(short?'inline':'')+'">'+root+'</span>':'')+'</div>'+this.healthHtml(s))+this.accessControl(s)+'</div><div class="pl-footer pl-service-footer"><div class="pl-pair"><button class="pl-secondary" data-action="toggle">'+(s.state==='paused'?'Resume':'Pause')+'</button><button class="pl-danger" data-action="stop">Stop</button></div><span></span><div class="pl-icons">'+refresh+'<button class="pl-icon" data-action="share" aria-label="Share service">'+icon('share')+'</button><button class="pl-icon" data-action="visit" aria-label="Open service">'+icon('open')+'</button></div></div></div>'+
      '<div class="pl-detail '+(detail==='stop'?'open':'')+'"><div class="pl-share-title">Stop this Service?</div><p style="margin:5px 0 0;color:#9ca3af;font-size:12px">This closes the public connection. The current address will stop working.</p><div class="pl-formactions"><button class="pl-secondary" data-action="cancel">Cancel</button><button class="pl-danger" data-action="confirm-stop">Stop Service</button></div></div></article>';
  };

  // A re-bind carries the target as it is: a dashboard target names no session.
  function targetBody(t, accessMode) {
    return t.kind==='dashboard' ? {kind:'dashboard',port:t.port,access_mode:accessMode}
                                : {session_id:t.session_id,port:t.port,access_mode:accessMode};
  }
  Controller.prototype.accessControl = function (s) {
    var mode=(s.target||{}).access_mode||'public';
    var labels={public:'Public',personal:'Personal',oidc:'Organization (OIDC)'};
    var descriptions={public:'Anyone with the link can access this service.',personal:'Your personal passkey is required for access.',oidc:'Visitors must sign in with your organization’s identity provider.'};
    if(s.target&&s.target.kind==='dashboard'){
      // The dashboard's gate is the personal passkey, always: the summary stays and there is no editor.
      return '<div class="pl-access-summary"><div class="pl-section-heading"><div class="pl-eyebrow">Access control</div></div><div class="pl-access-heading"><span>'+esc(labels.personal)+'</span></div><p>'+esc(descriptions.personal)+'</p></div>';
    }
    var heading='<div class="pl-access-summary"><div class="pl-section-heading"><div class="pl-eyebrow">Access control</div>'+(!s.target||s.remote?'':'<button class="pl-access-edit" data-action="access-edit" aria-label="Edit service access" title="Edit service access"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m16 3 5 5-12 12-6 1 1-6Z"/><path d="m14 5 5 5"/></svg></button>')+'</div>';
    if(this.open!=='access:'+s.reservation_id) return heading+'<div class="pl-access-heading"><span>'+esc(labels[mode])+'</span></div><p>'+esc(descriptions[mode])+'</p></div>';
    var self=this;
    var options=['public','personal','oidc'].map(function(value){
      var disabled=value==='oidc'&&!self.authentication.configured;
      var note=value==='personal'?'One gate passkey covers the dashboard and every Personal service.':value==='oidc'&&!self.authentication.configured?'Set up OIDC below first.':'';
      return '<label class="pl-access-option '+(disabled?'unavailable':'')+'"><input type="radio" name="access-'+esc(s.reservation_id)+'" value="'+value+'" '+(mode===value?'checked':'')+' '+(disabled?'disabled':'')+'><span><b>'+labels[value]+'</b><span>'+descriptions[value]+'</span>'+(note?'<small>'+note+'</small>':'')+'</span></label>';
    }).join('');
    return heading+'<fieldset class="pl-access-editor"><legend>Who can access this service?</legend>'+options+'<div class="pl-formactions"><button class="pl-secondary" data-action="access-cancel">Cancel</button><button class="pl-primary" data-action="access-save">Save access</button></div></fieldset></div>';
  };
  Controller.prototype.shareCard = function (s) {
    var detail = this.open === 'revoke:'+s.token;
    return '<article class="pl-card" data-share="'+esc(s.token)+'"><div class="pl-row"><div><div class="pl-share-title">'+esc(s.title)+'</div><div class="pl-subtitle">'+esc(s.description)+'</div>'+(s.expires_at?'<div class="pl-expiry">'+esc(relativeExpiry(s.expires_at))+'</div>':'')+'</div><div class="pl-share-footer"><button class="pl-secondary" data-action="view">View</button><span></span><div class="pl-pair">'+(s.expires_at?'<button class="pl-secondary" data-action="extend">Extend</button>':'')+'<button class="pl-danger" data-action="revoke">Revoke</button></div><span></span><div class="pl-icons"><button class="pl-icon" data-action="share" aria-label="Share link">'+icon('share')+'</button><button class="pl-icon" data-action="visit" aria-label="Open public link">'+icon('open')+'</button></div></div></div><div class="pl-detail '+(detail?'open':'')+'"><div class="pl-share-title">Revoke this Share?</div><p style="margin:5px 0 0;color:#9ca3af;font-size:12px">Anyone using this link will immediately lose access. This cannot be undone.</p><div class="pl-formactions"><button class="pl-secondary" data-action="cancel">Cancel</button><button class="pl-danger" data-action="confirm-revoke">Revoke Share</button></div></div></article>';
  };
  Controller.prototype.bind = function () {
    this.bindAuthentication();
    var self = this;
    this.root.querySelectorAll('[data-tab]').forEach(function (b) { b.onclick=function(){self.tab=b.dataset.tab;self.render();}; });
    this.root.querySelectorAll('[data-share-tab]').forEach(function (b) { b.onclick=function(){self.shareType=b.dataset.shareTab;self.render();}; });
    this.root.querySelectorAll('[data-service]').forEach(function (card) {
      var s=self.services.find(function(x){return x.reservation_id===card.dataset.service;});
      card.onclick=function(e){var a=e.target.closest('[data-action]');if(!a)return;self.serviceAction(a.dataset.action,s,card,a);};
    });
    this.root.querySelectorAll('[data-share]').forEach(function (card) {
      var s=self.shares.find(function(x){return x.token===card.dataset.share;});
      card.onclick=function(e){var a=e.target.closest('[data-action]');if(!a)return;self.shareAction(a.dataset.action,s,a);};
    });
    this.root.querySelectorAll('[data-zone]').forEach(function (card) {
      var z=self.zones.find(function(x){return x.zone===card.dataset.zone;});
      card.onclick=function(e){var a=e.target.closest('[data-action]');if(!a)return;self.zoneAction(a.dataset.action,z,card);};
    });
    var add=this.root.querySelector('[data-zone-add]');
    if(add){
      add.onclick=function(e){var a=e.target.closest('[data-action]');if(!a)return;self.zoneAction(a.dataset.action,null,add);};
      var zoneInput=add.querySelector('[data-field="zone"]');
      if(zoneInput) zoneInput.oninput=function(){
        self.zoneDraft=zoneInput.value.trim(); self.zoneStatus=null;
        var rec=self.zoneRecords(self.zoneDraft);
        add.querySelector('[data-role="preview"]').innerHTML='Services you publish here will appear as <b>'+esc('service.'+(self.zoneDraft||'autonomy.example.com').toLowerCase())+'</b>.';
        add.querySelector('[data-role="delegation"]').innerHTML=self.delegationHtml(rec);
        copyButtons(add);
        add.querySelector('[data-role="status"]').innerHTML='';
      };
    }
    copyButtons(this.root);
    var clear=this.root.querySelector('[data-action="clear-filter"]');
    if(clear) clear.onclick=function(){self.domainFilter='';self.render();};
  };
  Controller.prototype.zoneAction = function (action, z, card) {
    var self=this;
    if(action==='cancel'){this.open=null;this.zoneStatus=null;return this.render();}
    if(action==='zone-add'){this.open='zone:add';this.zoneStatus=null;return this.render();}
    if(action==='filter'){this.domainFilter=z.zone;return this.render();}
    if(action==='release'){this.open='zone-release:'+z.zone;return this.render();}
    if(action==='confirm-release'){
      return request('/api/network/serve-zones/'+encodeURIComponent(z.zone),{method:'DELETE',headers:{'X-Graph-Org':this.slug}}).then(function(){return self.refresh();}).catch(function(e){self.error=self.zoneReason(e);self.errorDetail='';self.render();});
    }
    if(action==='zone-claim'){
      var zone=card.querySelector('[data-field="zone"]').value.trim(); if(!zone)return;
      this.zoneDraft=zone; this.zoneStatus={kind:'busy'}; this.render();
      // A domain belongs to a registered organization: asked first, as before a
      // link. Not now leaves the form as it was.
      var registry=window.AutonomyRegistry, slug=this.slug;
      return Promise.resolve(registry&&slug!=='personal'?registry.ensureOrganization({org:slug,reason:'link'}):true).then(function(yes){
        if(!yes){self.zoneStatus=null;self.render();return false;}
        self.registered=true;
        if(self.orgUuid)return true;
        // Registered a moment ago: its id, and with it the two records, now.
        return request('/api/network/published-links',{headers:{'X-Graph-Org':slug}}).then(function(d){self.absorb(d);self.render();return true;},function(){self.render();return true;});
      }).then(function(go){
      if(!go)return;
      return request('/api/network/serve-zones',{method:'POST',headers:{'Content-Type':'application/json','X-Graph-Org':slug},body:JSON.stringify({zone:zone,binding_kind:'ns-token'})}).then(function(r){
        self.zoneStatus={kind:'ok',text:(r&&r.zone&&r.zone.zone)||zone};
        return request('/api/network/published-links',{headers:{'X-Graph-Org':self.slug}}).then(function(d){self.absorb(d);self.error='';self.errorDetail='';self.render();});
      });}).catch(function(e){self.zoneStatus={kind:'error',text:self.zoneReason(e)};self.render();});
    }
  };
  Controller.prototype.refresh = function () { var self=this; return request('/api/network/published-links',{headers:{'X-Graph-Org':this.slug}}).then(function(d){self.absorb(d);self.status={};self.open=null;self.error='';self.errorDetail='';self.render();}); };
  Controller.prototype.serviceAction = function (action,s,card,button) {
    if(action==='access-edit'){this.open='access:'+s.reservation_id;return this.render();}
    if(action==='access-cancel'){this.open=null;return this.render();}
    if(action==='access-save'){
      var chosen=card.querySelector('input[type="radio"]:checked'),controller=this;
      return request('/api/network/service-targets/'+encodeURIComponent(s.reservation_id),{method:'PUT',headers:{'Content-Type':'application/json','X-Graph-Org':this.slug},body:JSON.stringify(targetBody(s.target,chosen.value))}).then(function(){controller.open=null;return controller.refresh();}).catch(function(e){controller.fail(e);});
    }

    var self=this, url=s.origin;
    if(action==='share') return shareUrl(s.app_label,url,button).catch(function(e){self.fail(e);});
    if(action==='visit') return window.open(url,'_blank','noopener');
    if(action==='cancel'){this.open=null;return this.render();}
    if(action==='rename'){this.open='rename:'+s.reservation_id;return this.render();}
    if(action==='stop'){this.open='stop:'+s.reservation_id;return this.render();}
    if(action==='refresh') return this.refreshService(s);
    if(action==='toggle') return this.transition(s,s.state==='paused'?'active':'paused');
    if(action==='confirm-stop') return this.transition(s,'released');
    if(action==='save') {
      var app=card.querySelector('[data-field="app"]').value.trim(); if(!app)return;
      var zone=card.querySelector('[data-field="domain"]').value; var reserve={app_label:app}; if(zone) reserve.zone=zone;
      if(app===s.app_label && zone===(s.zone||'')){this.open=null;return this.render();}
      var oldTarget=s.target;
      request('/api/network/service-reservations',{method:'POST',headers:{'Content-Type':'application/json','X-Graph-Org':this.slug},body:JSON.stringify(reserve)}).then(function(r){
        if(!oldTarget)return r;
        return request('/api/network/service-targets/'+encodeURIComponent(r.reservation.reservation_id),{method:'PUT',headers:{'Content-Type':'application/json','X-Graph-Org':self.slug},body:JSON.stringify(targetBody(oldTarget,oldTarget.access_mode||'public'))}).then(function(){return r;});
      }).then(function(){return self.transition(s,'released');}).catch(function(e){self.fail(e);});
    }
  };
  Controller.prototype.transition = function(s,state){var self=this;return request('/api/network/service-reservations/'+encodeURIComponent(s.reservation_id)+'/state',{method:'PUT',headers:{'Content-Type':'application/json','X-Graph-Org':this.slug},body:JSON.stringify({state:state})}).then(function(){return self.refresh();}).catch(function(e){self.fail(e);});};
  Controller.prototype.shareAction = function(action,s,button){var self=this;if(action==='view'){api.close();return window.navigateTo?window.navigateTo(s.platform_url):window.location.assign(s.platform_url);}if(action==='share')return shareUrl(s.title,s.url,button).catch(function(e){self.fail(e);});if(action==='visit')return window.open(s.url,'_blank','noopener');if(action==='cancel'){this.open=null;return this.render();}if(action==='revoke'){this.open='revoke:'+s.token;return this.render();}if(action==='extend'){this.error='This link’s signed expiry cannot be changed in place yet.';return this.render();}if(action==='confirm-revoke'){// The operator is here: they sign the revoke themselves, so there is no request to wait on.
    return import('/static/js/components/link-central-approval.js').then(function(links){return links.operateLinkDirectly({op:'revoke',request:{org:self.slug,token:s.token},requester:'Published links'});}).then(function(execution){self.open=null;if(execution)return self.refresh();self.render();}).catch(function(e){self.fail(e);});}};


  Controller.prototype.authPanel=function(){
    var d=this.oidcDraft||(this.oidcDraft={provider:this.authentication.provider||'okta',issuer:this.authentication.issuer||'',client_id:this.authentication.client_id||'',secret:'',default_access:this.authentication.configured?this.authentication.default_access:'oidc'});
    var domains=Array.from(new Set(this.zones.filter(function(z){return z.state==='active';}).map(function(z){return z.zone;})));
    if(!domains.length)return '<div class="pl-zones"><div class="pl-eyebrow" style="margin:18px 0 6px">Authentication</div><article class="pl-card"><div class="pl-row"><div class="pl-subtitle">Require visitors to sign in with your organization’s identity provider to access published services.</div><div class="pl-footer" style="margin-top:10px"><button class="pl-secondary" data-oidc="open">Set up OIDC</button></div></div><div class="pl-detail '+(this.open==='oidc:setup'?'open':'')+'"><div class="pl-step-title">Add a custom domain before setting up OIDC.</div><p class="pl-step-text">Once verified, its callback URL will appear here to copy into your identity provider.</p><div class="pl-formactions"><button class="pl-secondary" data-oidc="cancel">Cancel</button><button class="pl-primary" data-oidc="domain">Add custom domain</button></div></div></article></div>';
    var rows=domains.map(function(domain){var uri='https://*.'+domain+'/oauth2/callback';return '<div class="pl-record" style="grid-template-columns:minmax(0,1fr)"><div class="pl-record-cell"><span class="pl-record-k">'+esc(domain)+'</span><code>'+esc(uri)+'</code><button type="button" class="pl-copy" data-copy="'+esc(uri)+'">Copy</button></div></div>';}).join('');
    return '<div class="pl-zones"><div class="pl-eyebrow" style="margin:18px 0 6px">Authentication</div><article class="pl-card"><div class="pl-row"><div class="pl-subtitle">'+(this.authentication.configured?'OIDC configured.':'Require visitors to sign in with your organization’s identity provider to access published services.')+'</div><div class="pl-footer" style="margin-top:10px"><button class="pl-secondary" data-oidc="open">'+(this.authentication.configured?'Configure OIDC':'Set up OIDC')+'</button></div></div><div class="pl-detail '+(this.open==='oidc:setup'?'open':'')+'"><form data-oidc-form><div class="pl-field"><label for="oidc-provider">Provider</label><select id="oidc-provider" data-oidc-field="provider"><option value="okta" '+(d.provider==='okta'?'selected':'')+'>Okta</option><option value="other" '+(d.provider==='other'?'selected':'')+'>Other OIDC provider</option></select></div>'+
      '<div class="pl-step"><div class="pl-step-title">'+(d.provider==='okta'?'1. Create the Okta application':'1. Create an OIDC client')+'</div><p class="pl-step-text">'+(d.provider==='okta'?'Applications → Create App Integration<br><b>OIDC – OpenID Connect · Web Application</b><br>Name: <b>Autonomy</b> · Grant type: <b>Authorization Code</b>':'Use Authorization Code, PKCE S256, form_post, and openid email profile scopes. Only Okta has been tested.')+'</p></div>'+
      '<div class="pl-step"><div class="pl-step-title">2. Sign-in redirect URIs</div><p class="pl-step-text">Add each URL below.'+(d.provider==='okta'?' Enable <b>Allow wildcard in sign-in redirect URI</b>.':' Wildcard support depends on your provider.')+'</p>'+rows+'<p class="pl-hint">'+(d.provider==='okta'?'Assignments → assign the users or groups who may sign in.':'Allow the users or groups who may sign in.')+'</p></div>'+
      '<div class="pl-step"><div class="pl-step-title">3. Copy these values back here</div><div class="pl-field" style="margin-top:10px"><label for="oidc-issuer">Issuer URL</label><input id="oidc-issuer" type="url" required data-oidc-field="issuer" placeholder="https://your-tenant.okta.com" value="'+esc(d.issuer)+'"><div class="pl-hint">'+(d.provider==='okta'?'Your Okta domain, without -admin.':'Your provider’s OIDC issuer URL.')+'</div></div><div class="pl-field" style="margin-top:10px"><label for="oidc-client">Client ID</label><input id="oidc-client" required data-oidc-field="client_id" value="'+esc(d.client_id)+'"></div><div class="pl-field" style="margin-top:10px"><label for="oidc-secret">Client secret</label><input id="oidc-secret" type="password" autocomplete="new-password" '+(this.authentication.configured?'':'required')+' data-oidc-field="secret" value="'+esc(d.secret)+'"></div></div><div class="pl-field"><label><input type="checkbox" style="width:auto;margin-right:8px" data-oidc-field="default_access" '+(d.default_access==='oidc'?'checked':'')+'> Default new services to Org (OIDC)</label><div class="pl-hint">Members can choose Public for individual services.</div></div><div class="pl-formactions"><button type="button" class="pl-secondary" data-oidc="cancel">Cancel</button><button class="pl-primary" type="submit">Save</button></div></form></div></article></div>';
  };
  Controller.prototype.bindAuthentication=function(){var self=this;
    this.root.querySelectorAll('[data-oidc]').forEach(function(b){b.onclick=function(){self.open=b.dataset.oidc==='open'?'oidc:setup':b.dataset.oidc==='domain'?'zone:add':null;self.render();if(b.dataset.oidc==='domain')self.root.querySelector('[data-zone-add]').scrollIntoView({block:'start',behavior:'smooth'});};});
    this.root.querySelectorAll('[data-oidc-field]').forEach(function(input){input.oninput=function(){self.oidcDraft[input.dataset.oidcField]=input.type==='checkbox'?(input.checked?'oidc':'public'):input.value;};if(input.tagName==='SELECT')input.onchange=function(){self.oidcDraft.provider=input.value;self.render();};});
    var form=this.root.querySelector('[data-oidc-form]');if(form)form.onsubmit=function(e){e.preventDefault();var d=self.oidcDraft;request('/api/network/service-auth',{method:'PUT',headers:{'Content-Type':'application/json','X-Graph-Org':self.slug},body:JSON.stringify({provider:d.provider,issuer:d.issuer,client_id:d.client_id,client_secret:d.secret,default_access:d.default_access})}).then(function(){self.oidcDraft=null;return self.refresh();}).catch(function(err){self.fail(err);});};
  };
  api.register({id:'published-links',label:'Published Links',windowTitle:'Published Services & Links',order:20,render:function(slug,opts){var root=document.createElement('section');root.className='published-links';root.innerHTML='<div class="orgset-loading">Loading…</div>';return request('/api/network/published-links',{headers:{'X-Graph-Org':slug}}).then(function(data){var controller=new Controller(slug,root,data);var focus=opts&&opts.focus;var share=focus&&controller.shares.find(function(s){return s.token===focus;});if(share){controller.tab='shares';controller.shareType=share.type;}controller.render();return root;});},count:function(){return lastCount?{text:lastCount,tone:'ready'}:null;}});
})();
