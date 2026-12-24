// Approved identity design 8492c7d3: production IO for its existing editor state.
// One editor, two targets (auto-334wu): your Personal profile, or your member
// profile in one organization (/api/orgs/<slug>/member-profile). The profile
// sheet points it at whichever row it opened; /account/profile uses Personal.
(function () {
  'use strict';
  function refusal(body) {
    const catalog = window.AutonomyOperatorMessages;
    const said = body && body.messages && catalog ? catalog.renderAll(body.messages) : '';
    return said || (body && body.error) || 'The profile could not be saved.';
  }
  async function request(url, options) {
    const response = await fetch(url, options);
    const body = await response.json();
    if (!response.ok || body.ok === false) throw new Error(refusal(body));
    return body;
  }
  function endpoints(target) {
    if (!target || target === 'personal') {
      return {read: '/api/identity/profile', write: '/api/identity/profile', method: 'PATCH',
        avatar: '/api/identity/profile/avatar',
        body: editor => ({display_name: editor.trimmedName, biography: editor.bio, initials: editor.initialsOverride.trim()})};
    }
    const base = '/api/orgs/' + encodeURIComponent(target) + '/member-profile';
    return {read: base, write: base, method: 'PUT', avatar: base + '/avatar',
      body: editor => ({display_name: editor.trimmedName, byline: editor.bio})};
  }
  // An organization row reads {display_name, byline, avatar_url, persisted};
  // the editor's state is Personal-shaped.
  function editorShape(target, profile) {
    if (!target || target === 'personal') return profile;
    return {display_name: profile.display_name, biography: profile.byline, initials_override: '',
      avatar_url: profile.avatar_url || null, persisted: profile.persisted};
  }
  window.profileEditor = function (initialTarget) {
    return {
      editTarget: initialTarget || 'personal',
      async loadTarget(target) {
        this.editTarget = target || 'personal';
        this.cancelPhoto(); this.nameError = ''; this.saveState = 'idle';
        try {
          const {profile} = await request(endpoints(this.editTarget).read);
          if (!profile) throw new Error('Create your personal identity before setting up your profile.');
          this.restore(editorShape(this.editTarget, profile));
        } catch (error) { this.nameError = error.message; }
      },
      view: 'settings', pTab: 'personal', organizations: [], hasProfile: false,
      name: '', bio: '', initialsOverride: '', photo: null, userName: '', userInitial: '',
      dirty: false, saveState: 'idle', nameError: '', saved: null,
      photoStage: 'none', photoError: '', uploadPct: 0, pendingPhoto: null,
      pendW: 0, pendH: 0, zoom: 1, offsetX: 0, offsetY: 0,
      async init() {
        try {
          const {profile} = await request('/api/identity/profile');
          if (!profile) throw new Error('Create your personal identity before setting up your profile.');
          this.restore(profile);
        } catch (error) { this.nameError = error.message; }
        try {
          const body = await request('/api/orgs');
          this.organizations = (body.orgs || []).map(entry => {
            const org = entry.org || {}, identity = entry.identity_resolved || {};
            return {slug: org.slug, name: identity.name || org.name || org.slug,
              initials: identity.initial || (identity.name || org.slug || '').slice(0, 2)};
          }).filter(org => org.slug && org.slug !== 'personal');
        } catch (error) { this.nameError = error.message; }
      },
      restore(profile) {
        this.saved = profile;
        this.name = profile.display_name || '';
        this.bio = profile.biography || '';
        this.initialsOverride = profile.initials_override || '';
        this.photo = profile.avatar_url || null;
        this.hasProfile = !!profile.persisted;
        this.dirty = false;
      },
      openOrganization(slug) { window.AutonomyOrgSettings.open(slug); },
      get trimmedName() { return this.name.trim(); },
      get avatarName() { return this.trimmedName || this.userName; },
      get derivedInitials() { return this.trimmedName.split(/\s+/).filter(Boolean).slice(0, 2).map(word => Array.from(word)[0]).join('').toUpperCase(); },
      get profileInitials() { return this.initialsOverride.trim() || this.derivedInitials; },
      get creating() { return !this.hasProfile; },
      get hasPhoto() { return !!this.photo; },
      get photoSrc() { return this.photo; },
      get pendingSrc() { return this.pendingPhoto; },
      get altText() { return 'Profile photo of ' + this.avatarName; },
      get _cover() { return Math.max(256 / this.pendW, 256 / this.pendH); },
      get _scale() { return this._cover * this.zoom; },
      get cropStyle() { return this.imageStyle(1); },
      get miniStyle() { return this.imageStyle(48 / 256); },
      imageStyle(f) {
        return 'width:' + (this.pendW * this._scale * f) + 'px;height:' + (this.pendH * this._scale * f) + 'px;transform:translate(' + (this.offsetX * f) + 'px,' + (this.offsetY * f) + 'px);';
      },
      _clamp() {
        this.offsetX = Math.max(256 - this.pendW * this._scale, Math.min(0, this.offsetX));
        this.offsetY = Math.max(256 - this.pendH * this._scale, Math.min(0, this.offsetY));
      },
      startDrag(e) { this._drag = {x: e.clientX, y: e.clientY, ox: this.offsetX, oy: this.offsetY}; e.target.setPointerCapture(e.pointerId); },
      onDrag(e) {
        if (!this._drag) return;
        this.offsetX = this._drag.ox + e.clientX - this._drag.x;
        this.offsetY = this._drag.oy + e.clientY - this._drag.y;
        this._clamp();
      },
      endDrag() { this._drag = null; },
      onZoom() {
        // Zoom around the centre of the viewport, not the image's top-left
        // corner: keep the source point under the centre where it was.
        const prev = this._zoomScale || this._scale;
        const next = this._scale;
        if (prev && next && prev !== next) {
          this.offsetX = 128 - (128 - this.offsetX) * next / prev;
          this.offsetY = 128 - (128 - this.offsetY) * next / prev;
        }
        this._zoomScale = next;
        this._clamp();
      },
      addPhoto() { this.photoError = ''; this.pickFile(); },
      // Your initials on a colour as the picture (initials-picture.js), made
      // here and stored as a photo is. Personal only.
      get pictureNotKept() { const IP = window.AutonomyInitialsPicture; return !!(IP && this.editTarget === 'personal' && IP.notKept()); },
      get pictureNotKeptLine() { const IP = window.AutonomyInitialsPicture; return IP ? IP.NOT_KEPT_LINE : ''; },
      initialsOpen: false, initialsBusy: false, initialsError: '', _initials: null, _drawn: null, _initialsWatched: false,
      openInitials() {
        const P = window.AutonomyInitialsPicture;
        if (!P) return;
        this.initialsError = ''; this.initialsOpen = true;
        this._initials = P.defaults(this.name || this.userName);
        this._initials.initials = this.initialsOverride;
        this.$nextTick(() => {
          if (!this.$refs.initialsHost) return;
          const drawn = P.mount(this.$refs.initialsHost, this._initials);
          // A changed name or initials redraw it while it is open, as in the step.
          if (!this._initialsWatched) {
            this._initialsWatched = true;
            const redraw = () => {
              if (!this.initialsOpen || !this._initials) return;
              this._initials.name = this.name || this.userName;
              this._initials.initials = this.initialsOverride;
              if (this._drawn) this._drawn.show();
            };
            this.$watch('name', redraw);
            this.$watch('initialsOverride', redraw);
          }
          this._drawn = drawn;
        });
      },
      async useInitials() {
        const P = window.AutonomyInitialsPicture;
        if (!P || !this._initials || this.initialsBusy) return;
        this.initialsBusy = true; this.initialsError = '';
        try {
          this._initials.name = this.name || this.userName;
          this._initials.initials = this.initialsOverride;
          const result = await P.save(this._initials);
          this.photo = result.avatar_url;
          this.hasProfile = true;
          if (this.saved) Object.assign(this.saved, {avatar_url: result.avatar_url}, {persisted: true});
          this.initialsOpen = false; this.changed();
        } catch (error) { this.initialsError = 'The picture could not be saved. Try again.'; }
        finally { this.initialsBusy = false; }
      },
      pickFile() { this.$refs.file.value = ''; this.$refs.file.click(); },
      async onFile(e) {
        const file = e.target.files && e.target.files[0];
        if (!file) return;
        try {
          if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) throw new Error('Choose a JPEG, PNG, or WebP photo.');
          if (file.size > 10 * 1024 * 1024) throw new Error('That photo exceeds the 10 MiB limit. Choose a smaller photo.');
          const img = new Image();
          const url = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = () => reject(new Error('That photo could not be read. Choose another photo.'));
            reader.readAsDataURL(file);
          });
          try {
            img.src = url;
            await img.decode();
            if (img.naturalWidth < 128 || img.naturalHeight < 128) throw new Error('Choose a photo at least 128 × 128 px.');
            if (img.naturalWidth * img.naturalHeight > 40000000) throw new Error('Choose a photo with no more than 40 million pixels.');
          } catch (error) { throw error; }
          this.releasePending();
          this.pendingPhoto = url;
          this.pendW = img.naturalWidth; this.pendH = img.naturalHeight;
          this.zoom = 1; this._zoomScale = this._scale;
          this.offsetX = (256 - this.pendW * this._scale) / 2; this.offsetY = (256 - this.pendH * this._scale) / 2; this._clamp();
          this.photoStage = 'cropping';
        } catch (error) { this.photoError = error.message; this.photoStage = 'error'; }
      },
      async applyCrop() {
        this.photoStage = 'uploading'; this.uploadPct = 0;
        try {
          // The approved editor exports precisely its square viewport. The
          // existing processor owns canonical WebP encoding and storage.
          const img = new Image(); img.src = this.pendingSrc; await img.decode();
          const canvas = document.createElement('canvas'); canvas.width = canvas.height = 512;
          canvas.getContext('2d').drawImage(img, -this.offsetX / this._scale, -this.offsetY / this._scale,
            256 / this._scale, 256 / this._scale, 0, 0, 512, 512);
          const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
          if (!blob) throw new Error('The selected crop could not be read. Choose another photo.');
          const form = new FormData(); form.append('avatar', blob, 'profile.png');
          form.append('crop', JSON.stringify({x: 0, y: 0, size: 1}));
          const result = await new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            xhr.open('POST', endpoints(this.editTarget).avatar);
            xhr.upload.onprogress = event => { if (event.lengthComputable) this.uploadPct = Math.round(event.loaded / event.total * 100); };
            xhr.onload = () => {
              try {
                const body = JSON.parse(xhr.responseText);
                if (xhr.status < 200 || xhr.status >= 300 || !body.ok) throw new Error(refusal(body));
                resolve(body.profile ? {avatar_url: body.profile.avatar_url} : body);
              } catch (error) { reject(error); }
            };
            xhr.onerror = () => reject(new Error('The photo could not be uploaded. Check your connection and try again.'));
            xhr.send(form);
          });
          this.photo = result.avatar_url;
          if (window.AutonomyInitialsPicture) window.AutonomyInitialsPicture.noteNotKept(false);
          this.hasProfile = true;
          if (this.saved) Object.assign(this.saved, result, {persisted: true});
          this.cancelPhoto(); this.changed();
        } catch (error) { this.photoError = error.message; this.photoStage = 'error'; }
      },
      releasePending() { this.pendingPhoto = null; },
      destroy() { this.releasePending(); },
      cancelPhoto() { this.photoStage = 'none'; this.releasePending(); this.photoError = ''; },
      askRemove() { this.photoStage = 'removeConfirm'; },
      async confirmRemove() {
        this.photoStage = 'uploading'; this.uploadPct = 0;
        try {
          await request(endpoints(this.editTarget).avatar, {method: 'DELETE'});
          this.photo = null;
          if (this.saved) Object.assign(this.saved, {avatar_url: null, avatar_attachment_id: null});
          this.cancelPhoto(); this.changed();
        } catch (error) { this.photoError = error.message; this.photoStage = 'error'; }
      },
      changed() { window.dispatchEvent(new CustomEvent('autonomy:identity-changed', {detail: {target: this.editTarget}})); },
      onEdit() { this.dirty = true; this.saveState = 'idle'; this.nameError = ''; },
      async save() {
        if (!this.trimmedName) { this.nameError = 'Add a display name so people can recognize you.'; return; }
        this.nameError = ''; this.saveState = 'saving';
        try {
          const target = endpoints(this.editTarget);
          const {profile} = await request(target.write, {method: target.method, headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(target.body(this))});
          this.restore(editorShape(this.editTarget, profile)); this.saveState = 'saved'; this.changed();
        } catch (error) { this.nameError = error.message; this.saveState = 'idle'; }
      },
      discard() { if (this.saved) this.restore(this.saved); this.nameError = ''; this.saveState = 'idle'; }
    };
  };
  // The /account/profile page: the Personal editor, as it shipped.
  window.personalProfile = function () { return window.profileEditor('personal'); };
})();
