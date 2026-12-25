/* The accept-invitation flow (auto-1ihgz, auto-yw5gz).
 *
 * Stepped, as a user walks it: opened bare, the page IS the paste step —
 * a full screen with a visible field and a Next button (parsing via the
 * network-free accept-invitation.js module). Public relay metadata is used
 * only for routing. The browser then authenticates the selected connector
 * with fragment k and obtains all human and ledger context over that channel.
 *
 * The bearer (#t=) is HELD in this page and reaches the organization only
 * inside the encrypted claim — it never enters an HTTP request, URL query,
 * or local dashboard endpoint. Controls appear only when their function
 * exists: the accept action appears once the organization has answered
 * over its own tunnel and said what you would be joining as. Accepting
 * opens the SHARED root control, which presents whichever factors this
 * identity has. No password anything, ever, on this page (I1).
 */
(function () {
  "use strict";

  function $(id) { return document.getElementById(id); }

  // The ledger bearer, held ONLY in this closure for the claim ceremony.
  // It is never written to storage or placed in an unencrypted request.
  var heldBearer = "";

  function decodeChannelPub(value) {
    var api = window.AutonomyAcceptInvitation;
    return api && api.decodeChannelPub ? api.decodeChannelPub(value) : null;
  }

  function readInputs() {
    var query = new URLSearchParams(location.search);
    var fragment = new URLSearchParams(location.hash.replace(/^#/, ""));
    return {
      org: query.get("org") || "",
      inviteRef: query.get("invite_ref") || "",
      relayHost: query.get("relay_host") || "",
      channelToken: fragment.get("channel_token") || "",
      channelPub: decodeChannelPub(fragment.get("k")),
      bearer: fragment.get("t") || "",
    };
  }

  // Only an invitation's own parts count; a setup code, an anchor or
  // anything else after the ? or the # is none.
  function hasInvitationParams() {
    var query = new URLSearchParams(location.search);
    var fragment = new URLSearchParams(location.hash.replace(/^#/, ""));
    return ["org", "invite_ref", "relay_host"].some(function (k) { return query.has(k); }) ||
      ["channel_token", "k", "t"].some(function (k) { return fragment.has(k); });
  }

  function looksComplete(inputs) {
    return (
      /^[0-9a-f-]{32,36}$/.test(inputs.org) &&
      /^[0-9a-f]{64}$/.test(inputs.inviteRef) &&
      /^[0-9a-f]{32}$/.test(inputs.channelToken) &&
      /^[0-9a-f]{64}$/.test(inputs.channelPub || "") &&
      /^[0-9a-f]{64}$/.test(inputs.bearer) &&
      /^https?:\/\/[^/]+$/.test(inputs.relayHost)
    );
  }

  // -- verified-org header (auto-r7kk4 fields), same guards as the bridge --
  // The org self-describes over the E2E tunnel; the values are trustworthy
  // because the org said them over a channel pinned to the invitation's own
  // root key. Re-validated here client-side even though the endpoint already
  // bounded them — a bare hex color and a bounded data: icon, never more.

  function safeIcon(value) {
    return (typeof value === "string" &&
            /^data:image\/(png|jpeg|gif|webp|svg\+xml);base64,[A-Za-z0-9+/=]+$/
              .test(value) && value.length <= 300000)
      ? value : null;
  }

  function safeColor(value) {
    return (typeof value === "string" && /^#[0-9a-fA-F]{6}$/.test(value))
      ? value : null;
  }

  function renderVerifiedHeader(reply) {
    var name = typeof reply.org_name === "string"
      ? reply.org_name.slice(0, 120) : "";
    if (name) {
      $("org-name").textContent = name;
      $("org-fallback").textContent = name.trim().charAt(0).toUpperCase();
    }
    var byline = typeof reply.org_description === "string"
      ? reply.org_description.slice(0, 300) : "";
    if (byline) $("org-byline").textContent = byline;
    var icon = safeIcon(reply.org_icon);
    if (icon) {
      $("org-icon").src = icon;
      $("org-icon").classList.remove("hidden");
      $("org-fallback").classList.add("hidden");
    }
    var accent = safeColor(reply.org_color);
    if (accent) {
      $("org-header").style.borderColor = accent;
      $("org-fallback").style.backgroundColor = accent;
    }
  }

  function renderProfile(prefix, profile) {
    var name = profile && typeof profile.display_name === "string"
      ? profile.display_name.trim().slice(0, 200) : "";
    if (!name) throw new Error("profile presentation unavailable");
    var tile = $(prefix + "-profile");
    var avatar = $(prefix + "-avatar");
    $(prefix + "-name").textContent = name;
    $(prefix + "-byline").textContent = typeof profile.byline === "string"
      ? profile.byline.slice(0, 300) : (profile.biography || "");
    avatar.replaceChildren();
    // The joiner's own photo is their Personal attachment (same-origin URL);
    // the inviter's rides the join context inline, because the joiner cannot
    // fetch an organization attachment before they are a member.
    var image = typeof profile.avatar === "string" &&
      (/^data:image\/(jpeg|png|webp);base64,[A-Za-z0-9+/=]+$/.test(profile.avatar) ||
        /^\/api\/attachment\/[0-9a-f-]+(\?org=[A-Za-z0-9_-]+)?$/.test(profile.avatar))
      ? profile.avatar : null;
    if (image) {
      var img = document.createElement("img");
      img.src = image;
      img.alt = "Profile photo of " + name;
      avatar.appendChild(img);
    } else {
      avatar.textContent = profile.initials || name.split(/\s+/).slice(0, 2)
        .map(function (part) { return part.charAt(0); }).join("").toUpperCase();
    }
    tile.classList.remove("hidden");
  }

  var inviterName = '';   // who invited, for the waiting words

  function renderPresentation(presentation, joiningProfile) {
    // The joiner's own profile goes with the claim; the page no longer shows
    // it (design 946b0cec), but a request without a name is never sent.
    if (!joiningProfile || typeof joiningProfile.display_name !== "string" || !joiningProfile.display_name.trim()) {
      throw new Error("profile presentation unavailable");
    }
    if (!presentation || !presentation.sponsorName) {
      throw new Error("inviter profile presentation unavailable");
    }
    inviterName = presentation.sponsorName;
    renderProfile("inviter", {
      display_name: presentation.sponsorName,
      byline: presentation.sponsorByline,
      avatar: presentation.sponsorAvatar,
    });
  }

  // This person's own Personal profile, read from this dashboard's own
  // origin (the same API the Account settings editor saves through). It is
  // what the Joining-as tile shows and what the claim carries.
  function loadJoiningProfile() {
    return fetch("/api/identity/profile", { cache: "no-store" }).then(function (response) {
      if (!response.ok) throw new Error("joining profile unavailable");
      return response.json();
    }).then(function (body) {
      if (!body || !body.profile) throw new Error("joining profile unavailable");
      return body.profile;
    });
  }

  // Routing identifiers are shown only as secondary technical details. No
  // organization identity is inferred from the untrusted public envelope.
  function fillOrgStep(context) {
    $("step-org").classList.remove("hidden");
  }

  // Public metadata supplies routing only. k and t are closure-held values and
  // are absent from this URL, request body, and the returned registry envelope.
  function fetchEnvelope(inputs) {
    return fetch("/api/network/invite/resolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ relay_host: inputs.relayHost, channel_token: inputs.channelToken }),
    }).then(function (r) {
      if (!r.ok) throw new Error("organization unreachable");
      return r.json();
    }).then(function (envelope) {
      if (!envelope || !envelope.ok ||
          !/^[0-9a-f-]{32,36}$/.test(envelope.org || "") ||
          !/^[0-9a-f]{64}$/.test(envelope.invite_ref || "")) {
        throw new Error("organization unreachable");
      }
      inputs.org = envelope.org;
      inputs.inviteRef = envelope.invite_ref;
      return inputs;
    });
  }

  function showPasteStep() {
    $("step-paste").classList.remove("hidden");

    var input = $("invite-input");
    var hint = $("paste-hint");
    input.focus();
    function go() {
      var api = window.AutonomyAcceptInvitation;
      if (!api) {
        hint.textContent =
          "Something went wrong loading this page — reload and try again.";
        return;
      }
      var result = api.acceptPastedLink(input.value, {
        // A handoff link still navigates locally (its fragment survives the
        // hop); the org step then renders from the URL on reload.
        navigate: function (dest) { location.assign(dest); },
        // A relay share link resolves routing metadata through this dashboard. The
        // fragment values are held here and never sent with that request.
        resolve: function (parsed) {
          heldBearer = parsed.bearer;
          $("step-paste").classList.add("hidden");
          fetchEnvelope(parsed).then(showOrgStep)
            .catch(function () { reportTerminal({
              state: "link-lost", reason: "org-unreachable",
            }); });
        },
      });
      if (result.kind === "error") hint.textContent = result.reason;
    }
    $("next").addEventListener("click", go);
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter") go();
    });
  }

  // The org step reached with a handoff link's context already in the URL.
  // The minimal id + invite ref render immediately; if the link also named
  // its relay host, the verified header lights up over this origin too.
  function showOrgStep(inputs) {
    heldBearer = inputs.bearer;
    inviteRefNow = inputs.inviteRef;      // the workspace-access choice is kept by it
    fillOrgStep({ org: inputs.org, inviteRef: inputs.inviteRef });
    // Open the org's own channel to learn what this invitation grants. The
    // accept control appears only if that answer arrives; an organization we
    // cannot reach offers no action, which is the honest state.
    connectSession(inputs)
      .then(function (state) {
        if (!state) return;
        if (state.state === "org") {
          if (session.brand && session.brand.orgName) {
            renderVerifiedHeader({
              org_name: session.brand.orgName,
              org_description: session.brand.orgDescription,
              org_color: session.brand.orgColor,
              org_icon: session.brand.orgIcon,
            });
          }
          session.grantedRole = state.grantedRole;
          loadJoiningProfile().then(function (profile) {
            session.joiningProfile = profile;
            renderPresentation(session.context.presentation, profile);
            offerAccept(state);
            wireAccept(inputs);
          }).catch(function (error) { reportTerminal({
            state: "closed",
            reason: /inviter/.test(String(error && error.message))
              ? "inviter-profile-unavailable" : "joining-profile-unavailable",
          }); });
          return;
        }
        reportTerminal(state);
      })
      .catch(function () { reportTerminal({
        state: "link-lost", reason: "org-unreachable",
      }); });
  }

  // ---- accepting --------------------------------------------------------
  // The join session, once connected. Held so the page can be closed and
  // reopened on the same link without re-deriving anything it already knows.
  var session = null;

  function show(id, on) {
    var node = $(id);
    if (node) node.classList[on ? "remove" : "add"]("hidden");
  }

  function article(word) {
    return /^[aeiou]/i.test(String(word || "")) ? "an" : "a";
  }

  function say(id, text) {
    var node = $(id);
    if (node) node.textContent = text;
  }

  // The org answered: we now know the role, so the action can appear.
  function offerAccept(context) {
    var role = context && context.grantedRole;
    if (!role) return;
    var line = $("joins-line");
    if (line) {
      line.replaceChildren(document.createTextNode("Role: "));
      var b = document.createElement("b");
      b.textContent = String(role).charAt(0).toUpperCase() + String(role).slice(1);
      line.appendChild(b);
    }
    // The lines and the choice name the organization: only with its name,
    // never a sentence with a gap.
    var name = knownOrgName();
    Array.prototype.forEach.call(document.querySelectorAll(".njoin .org-name-here"), function (n) { n.textContent = name; });
    show("invite-gets", !!name);
    show("invite-access-box", !!name);
    readWorkspaceAccess();
    show("accept-block", true);
  }

  // How far this organization's workspaces may reach on the person's
  // computers: chosen here, kept on this computer with the invitation until
  // the joining is through (the join's own finish reads it). Sandboxed until
  // somebody chooses otherwise.
  var inviteRefNow = "";

  function accessAddress() {
    return "/api/network/join/workspace-access?invite_ref=" + encodeURIComponent(inviteRefNow || "");
  }

  function chosenFull() {
    var full = document.querySelector('.njoin input[name="workspace-access"][value="full"]');
    return !!(full && full.checked);
  }

  // Once the person has tapped a choice, what comes back late changes nothing.
  var accessTouched = false;
  // What the kept choice said when read (true/false), or undefined when it
  // couldn't be read or hasn't come.
  var accessRead;
  if (typeof document !== "undefined") {
    // By click: a tap on the choice that is chosen already fires no change.
    document.addEventListener("click", function (event) {
      if (event.target && event.target.name === "workspace-access") accessTouched = true;
    });
  }

  function readWorkspaceAccess() {
    if (!inviteRefNow) return Promise.resolve();
    return fetch(accessAddress(), { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (body) {
        if (!body || body.full === null || body.full === undefined) return;
        accessRead = !!body.full;
        if (accessTouched) return;
        var pick = document.querySelector('.njoin input[name="workspace-access"][value="' + (body.full ? "full" : "sandboxed") + '"]');
        if (pick) pick.checked = true;
      })
      .catch(function () { /* Sandboxed stands */ });
  }

  async function keepWorkspaceAccess() {
    var full = chosenFull();             // read once: a tap meanwhile is the next keep's
    // What's shown is exactly the kept choice and nobody touched it: keep
    // nothing, so an older choice never comes back as if said just now.
    if (!accessTouched && accessRead !== undefined && accessRead === full) return;
    var response = await fetch(accessAddress(), {
      method: "PUT", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ full: full }),
    });
    var body = await response.json().catch(function () { return {}; });
    if (!response.ok || body.full !== full) {
      throw new Error(body.error || "Your choice couldn’t be kept. Try again.");
    }
  }

  function showWaiting(orgName) {
    show("accept-block", false);
    show("waiting-block", true);
    say("waiting-line", "Waiting for " + (orgName || "the organization"));
    // Who lets them in, and where: the request shows only in the
    // organization's Join requests today.
    say("waiting-who", (inviterName ? inviterName + " or somebody else there" : "Somebody there")
      + " has to let you in. Tell them: on their dashboard they open the members of "
      + (orgName || "the organization") + ", and your request stands at the top.");
  }

  function showAdmitted(orgName, role) {
    show("accept-block", false);
    show("waiting-block", false);
    show("done-block", true);
    say("done-line", "You joined " + (orgName || "the organization")
      + (role ? " as " + article(role) + " " + role : "") + ".");
  }

  // Admitted by the organization's ledger: now make it exist HERE. The
  // install material comes over the same authenticated channel and is handed
  // to this dashboard, which re-folds and verifies it before creating the
  // organization locally. A failure is shown honestly: the admission stands
  // on the organization's side, but this machine is not set up yet.
  function installAdmitted(orgName, role) {
    var inputs = session && session.inputs;
    return session.bootstrap().then(function (material) {
      // The organization says its own name here, also when the page didn't
      // know it (a used invitation): every later line uses it.
      if (material && material.org_name) orgName = String(material.org_name).trim() || orgName;
      return fetch("/api/network/join/outcome", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          org_uuid: inputs.org,
          genesis_id: session.context.genesisId,
          invite_ref: inputs.inviteRef,
          persona_pub: session.personaPub,
          // The install needs a name: without the organization's own (it
          // comes only with a valid colour), its short name stands in here.
          org_name: material.org_name || orgName || material.org_slug || "",
          org_slug: material.org_slug || "",
          org_byline: material.org_description || "",
          org_color: material.org_color || "",
          events: material.events,
          binding: material.binding,
          member_profiles: material.member_profiles || [],
          // The sponsor's reachability rows seed this machine's first
          // contact addresses (install seed, never the org sets), and the
          // sponsor's current membership checkpoint is what install adopts
          // by folding the bundled events at its head: the joiner never
          // asks the registry for a checkpoint that cannot include it yet.
          reachability_rows: material.reachability_rows || [],
          checkpoint: material.checkpoint || null,
        }),
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) {
          if (!response.ok || body.ok === false) {
            throw new Error(body.error || ("install refused (" + response.status + ")"));
          }
          return body;
        });
      });
    }).then(function (installed) {
      showAdmitted(orgName, role);
      if (installed && installed.org) {
        window.dispatchEvent(new CustomEvent("autonomy:orgs-changed"));
      }
      // Installed but not adopted (the bundle's record did not fold, or
      // carried none): one recovery from the registry's current record by
      // the same fold-adoption, so the member is not left waiting for a
      // sign-on. Under checkpoint-at-admission that record's head is this
      // member's own claim, which the install just wrote.
      var recovered = (installed && installed.org && installed.checkpoint && installed.checkpoint.ok === false)
        ? fetch("/api/network/membership-checkpoint/adopt", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ org: installed.org }),
        }).catch(function () { return null; })
        : Promise.resolve(null);
      // The organization exists here now; mint what this machine needs for
      // it in the same opening (or one more, after a delayed admission).
      return recovered.then(function () {
        return installed && installed.org ? finishSetup(installed.org, orgName) : null;
      });
    }).catch(function (error) {
      zeroHeld();
      showAdmitted(orgName, role);
      say("done-line", "You joined " + (orgName || "the organization")
        + ", but this machine could not set it up: "
        + ((error && error.message) || String(error)));
      offerFinishNow(orgSlug, orgName);
      return null;
    });
  }

  // One live join session over the org's own channel. Every module is
  // imported here rather than at load: this page is a classic script, and
  // nothing below is needed until someone actually accepts.
  // The root opened for the claim, held by THIS page only while an
  // immediate admission's install is in flight, so the same opening also
  // sets the organization up on this machine (one joiner window under a
  // self-admitting role; OrgAdmission.tla final rules). Zeroed the moment
  // the claim goes pending, and after the set-up either way.
  var heldSeed = null;
  var heldTimer = null;
  var openRootControl = null;
  // The window has a length: a stalled install must not keep the root in
  // page memory; past this, the set-up asks for the root again.
  var HELD_SEED_MS = 120000;
  function zeroHeld() {
    if (heldTimer) { clearTimeout(heldTimer); heldTimer = null; }
    if (heldSeed) { heldSeed.fill(0); heldSeed = null; }
  }
  function openRootHeld(options) {
    return openRootControl(options).then(function (opened) {
      zeroHeld();
      if (opened && opened.seed) {
        heldSeed = new Uint8Array(opened.seed);
        heldTimer = setTimeout(zeroHeld, HELD_SEED_MS);
      }
      return opened;
    });
  }

  function connectSession(inputs) {
    return Promise.all([
      import("/static/js/join/accept-controller.js"),
      import("/static/js/join/channel-factory.js"),
      import("/static/js/join/ceremony.js"),
      import("/static/js/ceremony/open-root.js"),
    ]).then(function (mods) {
      var JoinSession = mods[0].JoinSession;
      var openChannel = mods[1].openChannel;
      var makeRootCeremony = mods[2].makeRootCeremony;
      var makeRootIdentityCeremony = mods[2].makeRootIdentityCeremony;
      openRootControl = mods[3].openRoot;
      session = new JoinSession({
        inputs: inputs,
        openChannel: openChannel,
        runCeremony: makeRootCeremony({ openRoot: openRootHeld }),
        runIdentityCeremony: makeRootIdentityCeremony({ openRoot: openRootHeld }),
      });
      return session.connect();
    });
  }

  // Set the organization up on this machine in the same opening: the
  // sign-in's own three phases, scoped by the server to what this machine
  // lacks (the org's storage delegate, its serve certificate, the fleet
  // runtime with the org's sync certificate). Uses the seed held from the
  // claim when the admission was immediate; otherwise opens the root once
  // more, which is the joiner's second window under an approval role.
  function offerFinishNow(orgSlug, orgName) {
    var button = $("finish-now");
    if (!button) return;
    show("finish-now-row", true);
    var busy = false;
    button.onclick = function (event) {
      event.preventDefault();
      if (busy) return;
      busy = true;
      Promise.resolve(finishSetup(orgSlug, orgName)).finally(function () { busy = false; });
    };
  }

  function finishSetup(orgSlug, orgName) {
    var opening = heldSeed
      ? Promise.resolve({ seed: heldSeed })
      : openRootControl({
        title: "Finish setting up " + (orgName || "the organization") + " on this machine",
        detail: "Unlock your identity once more to mint this machine's keys for the organization.",
      });
    return opening.then(function (opened) {
      if (!opened || !opened.seed) {
        // Closed: the keys are still missing, so the way to finish stays
        // right here, not only at some later sign-in.
        say("setup-line", "This computer doesn't have " + (orgName || "the organization")
          + "'s keys yet. Finish now with your password or passkey; otherwise it happens at your next sign-in.");
        offerFinishNow(orgSlug, orgName);
        return null;
      }
      var seed = new Uint8Array(opened.seed);
      if (opened.seed !== heldSeed) opened.seed.fill(0);
      zeroHeld();
      return import("/static/js/ceremony/signon-phases.js").then(function (phases) {
        // Scoped to the joined organization: no other organization's
        // maintenance runs, or is reported, on this page.
        return phases.fetchPreparation(window.fetch.bind(window), { org: orgSlug }).then(function (encrypted) {
          return phases.prepareSignon(seed, encrypted, window.AutonomyNetworkSession);
        }).then(function (prepared) {
          seed.fill(0);
          return phases.submitSignon(prepared, window.fetch.bind(window));
        });
      }).then(function (report) {
        var failed = (report && report.failed || []).filter(function (f) { return f.org === orgSlug; });
        if (failed.length) {
          say("setup-line", "This machine is not fully set up for " + (orgName || "the organization")
            + " yet: " + failed.map(function (f) { return f.step + " (" + f.error + ")"; }).join("; ")
            + ". Try again with Finish now, or sign in again.");
          offerFinishNow(orgSlug, orgName);
        } else {
          show("finish-now-row", false);
          say("setup-line", "This machine is set up for " + (orgName || "the organization")
            + ": it can sync with the organization now.");
        }
        return report;
      }).catch(function (error) {
        seed.fill(0);
        say("setup-line", "This machine could not be set up for " + (orgName || "the organization")
          + ": " + ((error && error.message) || String(error)) + ". Try again with Finish now, or sign in again.");
        offerFinishNow(orgSlug, orgName);
        return null;
      });
    }).catch(function (error) {
      zeroHeld();
      say("setup-line", "Set-up was not completed: " + ((error && error.message) || String(error)));
      return null;
    });
  }

  // How it ended, in words. "waited": this page's own request had gone in.
  function endingLine(state) {
    var reason = state && state.reason;
    if (reason === "org-unreachable") {
      return "Nobody there can be reached right now. The invitation still counts: try again later.";
    }
    if (state && state.waited) {
      if (reason === "invite-expired" || reason === "claim-expired") {
        return "Nobody let you in before this expired. Ask for a new invitation.";
      }
      if (reason === "invite-already-claimed" || reason === "invite-exhausted") {
        return "Somebody else used this invitation before you were let in. Ask for a new one.";
      }
      if (reason === "invite-withdrawn") {
        return "This invitation was withdrawn. Ask the person who invited you.";
      }
    }
    return reason ? "This invitation cannot be used: " + reason : "This invitation cannot be used.";
  }

  function reportTerminal(state) {
    show("accept-block", false);
    show("waiting-block", false);
    say("accept-hint", endingLine(state));
    show("accept-block", true);
    var button = $("accept");
    if (button) button.classList.add("hidden");
    // A used-up invitation is not a closed door for the person it admitted:
    // when the organization still names its ledger, the one control on this
    // step becomes "Finish joining" and continues from the approved request
    // (status, then install) -- no second request is ever signed.
    if (state && state.resumable && session) offerResume(button);
  }

  // The organization's own name, when it has answered; '' otherwise.
  function knownOrgName() {
    var name = (session && session.brand && session.brand.orgName) || "";
    return String(name).trim();
  }

  function offerResume(button) {
    // Only what is known: that the invitation was used, and the
    // organization's name where it is here already.
    say("accept-hint", "This invitation has been used. If it was you, finish joining.");
    var hint = $("accept-hint");
    if (hint) hint.classList.add("plain");      // nothing went wrong
    say("joins-line", "");
    show("invite-gets", false);
    // The choice was made when asking and is kept; what was said later on
    // the organization's page stands. Finishing neither shows nor keeps it.
    show("invite-access-box", false);
    var name = knownOrgName();
    show("invite-kicker", false);         // used: the name alone
    show("org-name", !!name);
    if (!name) show("org-fallback", false);
    if (!button) return;
    button.textContent = "Finish joining";
    button.classList.remove("hidden");
    button.disabled = false;
    button.onclick = function () {
      button.disabled = true;
      say("accept-hint", "");
      if (hint) hint.classList.remove("plain");   // what goes wrong now is red
      var brandName = knownOrgName();     // never the heading's stand-in
      session.resume()
        .then(function (result) {
          if (result === null) { button.disabled = false; return null; }
          if (result.state === "pending") { zeroHeld(); showWaiting(brandName); return poll(brandName, null); }
          if (result.state === "admitted") { return installAdmitted(brandName, null); }
          reportTerminal(result);
          return null;
        })
        .catch(function (error) {
          button.disabled = false;
          say("accept-hint", (error && error.message) || String(error));
        });
    };
  }

  function wireAccept(inputs) {
    var button = $("accept");
    if (!button) return;
    var cancel = $("invite-cancel");
    if (cancel) cancel.addEventListener("click", function () { window.location.assign("/"); });
    button.addEventListener("click", function () {
      button.disabled = true;
      say("accept-hint", "");
      var brandName = knownOrgName();     // never the heading's stand-in
      var role = (session && session.brand && session.grantedRole) || null;
      // The choice is kept first; without it no request goes out.
      keepWorkspaceAccess().then(function () { return session.accept(); })
        .then(function (result) {
          // Cancelled ceremony: nothing was signed and nothing was sent.
          if (result === null) { zeroHeld(); button.disabled = false; return null; }
          if (result.state === "pending") { zeroHeld(); showWaiting(brandName); return poll(brandName, role); }
          if (result.state === "admitted") { return installAdmitted(brandName, role); }
          zeroHeld();
          reportTerminal(result);
          return null;
        })
        .catch(function (error) {
          zeroHeld();
          button.disabled = false;
          say("accept-hint", (error && error.message) || String(error));
        });
    });
  }

  // Approval and admission are somebody else's actions (the approver's
  // admission event carries this signed claim), so this waits rather than
  // asking the user to do anything more.
  function poll(brandName, role) {
    return session.pollUntilTerminal({
      onProgress: function () {},
    }).then(function (result) {
      if (!result) return null;
      if (result.state === "admitted") { return installAdmitted(brandName, role); }
      if (result.state === "pending" || result.state === "pending-timeout") return null;
      reportTerminal(result);
      return null;
    });
  }

  function render() {
    if (!hasInvitationParams()) {
      showPasteStep();
      return;
    }
    var inputs = readInputs();
    if (!looksComplete(inputs)) {
      $("step-broken").classList.remove("hidden");
      return;
    }
    showOrgStep(inputs);
  }

  // The workspace-access choice, for its tests.
  var accessForTests = {
    read: function () { return readWorkspaceAccess(); },
    keep: function () { return keepWorkspaceAccess(); },
    setInvite: function (ref) { inviteRefNow = ref; },
  };

  if (typeof module === "object" && module.exports) {
    module.exports = {
      safeIcon: safeIcon, safeColor: safeColor, looksComplete: looksComplete,
      endingLine: endingLine,
      _access: accessForTests,
    };
  }

  if (typeof window !== "undefined") {
    // The dashboard shell injects the /pages/network-join fragment and then
    // calls render(); a document that already carries the markup (tests,
    // fixtures) renders itself.
    window.AutonomyNetworkJoin = { render: render, _access: accessForTests };
    if (typeof document !== "undefined" && document.getElementById("step-paste")) {
      if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", render);
      } else {
        render();
      }
    }
  }
})();
