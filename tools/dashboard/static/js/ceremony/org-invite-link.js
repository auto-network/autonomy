/* An organization invitation and its org:join join link, in one approval
 * (auto-xvqxz): the Membership screen's invite, shared with Central's
 * org_invite review (auto-yhsbs.10) so there is one way to do it.
 *
 * prepareInviteLink runs after the dialog's single unlock: it mints the
 * invitation (mintOrgInvite -- a bearer, or bound to invitePub) and prepares
 * and signs the publish of its join link with the same opened root.
 * publishInviteLink executes that signed publish. Neither shows anything:
 * the caller's dialog does, and the caller keeps what it alone needs (the
 * Membership screen retains a bearer on the grant row; Central's review
 * keeps nothing). An error after the mint carries ``minted`` so the caller
 * can say the signed invitation exists without a link. */

// A link operation's refusal carries its reason in `detail`.
async function linkOperation(fetchImpl, url, body) {
  const res = await fetchImpl(url, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || data.error || ('HTTP ' + res.status));
  return data;
}

export async function prepareInviteLink({
  fetchImpl, mintOrgInvite, linkSigning, opened,
  org, orgUuid, genesisId, role, expiry, maxUses = null, invitePub = null, label = '',
}) {
  const minted = await mintOrgInvite({
    fetchImpl, org, genesisId, personalRootSeed: opened.seed, role, expiry, maxUses, invitePub,
  });
  try {
    const prepared = await linkOperation(fetchImpl, '/api/links/operations', {
      op: 'publish',
      request: {
        org, target_uuid: orgUuid, target_type: 'org:join',
        invite_ref: minted.inviteId, expires_at: minted.expiry,
        meta: label ? { label } : {},
      },
    });
    const signing = prepared.signing || {};
    const blocking = signing.blocking_error
      || (signing.binding_drift ? 'This organization changed after the request was prepared. Close it and ask again.' : '')
      || (!signing.registry_request ? 'This request is missing its auto.network details. Close it and try again.' : '');
    if (blocking) throw new Error(blocking);
    const req = {
      op: 'publish', orgSlug: org, orgUuid: signing.org_uuid || null,
      fixedExpiry: true, registryRequest: signing.registry_request,
    };
    req.allowSessionApprovals = linkSigning._matchingApprovalAuthority(req);
    const signed = await linkSigning.signLinkWithOpenRoot(req, opened);
    return { minted, operationId: prepared.operation_id, signed };
  } catch (error) {
    error.minted = minted;
    throw error;
  }
}

export async function publishInviteLink({ fetchImpl, prepared }) {
  try {
    const response = await linkOperation(fetchImpl,
      '/api/links/operations/' + encodeURIComponent(prepared.operationId),
      { envelope: prepared.signed.envelope });
    const execution = response.execution || {};
    if (execution.ok !== true) {
      const error = new Error(execution.error || 'The link could not be published.');
      error.minted = prepared.minted;
      throw error;
    }
    return execution;
  } finally {
    prepared.signed.envelope = null;
  }
}

export default { prepareInviteLink, publishInviteLink };
