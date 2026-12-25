/**
 * Deep-link validation & confirmation guard for incoming native URIs
 * (`nosignalmaps://`, `nosignalmesh://`, `terrazim://`).
 *
 * Ensures untrusted BROWSABLE deep links from web pages, QR codes, or third-party
 * apps are strictly validated and ALWAYS require explicit user confirmation
 * before triggering outbound fetches or applying UI profile changes.
 */

import { decodeCustomUiUri, resolveCustomUiFetchCandidates } from './custom_ui_registry';

export const MAX_DEEP_LINK_BYTES = 4096;
const ALLOWED_DEEP_LINK_SCHEMES = new Set(['nosignalmaps:', 'nosignalmesh:', 'terrazim:']);
const CONTROL_CHAR_RE = /[\u0000-\u001F\u007F]/;

export type DeepLinkValidationResult =
  | {
      ok: true;
      kind: 'custom_ui';
      uri: string;
      requiresConfirmation: true;
      hasRemoteSource: boolean;
      sourceRef?: string;
      summary: string;
    }
  | {
      ok: true;
      kind: 'mission_drop';
      uri: string;
      requiresConfirmation: true;
      summary: string;
    }
  | {
      ok: false;
      reason: string;
    };

export function validateIncomingDeepLink(rawUri: string): DeepLinkValidationResult {
  if (typeof rawUri !== 'string') {
    return { ok: false, reason: 'Deep link must be a string.' };
  }
  const trimmed = rawUri.trim();
  if (!trimmed) {
    return { ok: false, reason: 'Empty deep link.' };
  }
  const byteLen = new TextEncoder().encode(trimmed).length;
  if (byteLen > MAX_DEEP_LINK_BYTES) {
    return { ok: false, reason: `Deep link exceeds ${MAX_DEEP_LINK_BYTES} byte limit.` };
  }
  if (CONTROL_CHAR_RE.test(trimmed)) {
    return { ok: false, reason: 'Deep link contains disallowed control characters.' };
  }

  const schemeMatch = /^([a-z][a-z0-9+.-]*):\/\//i.exec(trimmed);
  if (!schemeMatch) {
    return { ok: false, reason: 'Unsupported or malformed deep link scheme.' };
  }
  const scheme = `${schemeMatch[1].toLowerCase()}:`;
  if (!ALLOWED_DEEP_LINK_SCHEMES.has(scheme)) {
    return { ok: false, reason: `Disallowed deep link scheme "${scheme}".` };
  }

  // Reject embedded userinfo (`scheme://user:pass@host`) or backslashes
  const afterScheme = trimmed.slice(schemeMatch[0].length);
  const authority = afterScheme.split(/[/?#]/, 1)[0] ?? '';
  if (!authority || authority.includes('@') || authority.includes('\\')) {
    return { ok: false, reason: 'Malformed deep link authority.' };
  }

  // Custom UI profile links (`nosignalmaps://ui?...` or legacy `terrazim://ui?...`)
  if (/^(?:nosignalmaps|terrazim):\/\/ui\?/i.test(trimmed)) {
    const decoded = decodeCustomUiUri(trimmed);
    if (decoded.kind === 'error') {
      return { ok: false, reason: decoded.errors[0] ?? 'Invalid Custom UI link.' };
    }
    if (decoded.kind === 'source') {
      const resolved = resolveCustomUiFetchCandidates(decoded.sourceRef);
      if ('error' in resolved) {
        return { ok: false, reason: resolved.error };
      }
      return {
        ok: true,
        kind: 'custom_ui',
        uri: trimmed,
        requiresConfirmation: true,
        hasRemoteSource: true,
        sourceRef: resolved.canonicalRef,
        summary: `Remote Custom UI (${resolved.canonicalRef})`,
      };
    }
    return {
      ok: true,
      kind: 'custom_ui',
      uri: trimmed,
      requiresConfirmation: true,
      hasRemoteSource: false,
      summary: `Custom UI "${decoded.profile.name}" v${decoded.profile.version}`,
    };
  }

  // Reject bare/invalid UI links without query parameters
  if (/^(?:nosignalmaps|terrazim):\/\/ui(?:[/?#]|$)/i.test(trimmed)) {
    return { ok: false, reason: 'Custom UI deep link is missing payload parameters.' };
  }

  // Mission / NoSignalDrop / Mesh links (`nosignalmaps://m?...`, `nosignalmesh://...`, etc.)
  if (!/^[a-z0-9._-]+$/i.test(authority)) {
    return { ok: false, reason: 'Invalid deep link route.' };
  }
  return {
    ok: true,
    kind: 'mission_drop',
    uri: trimmed,
    requiresConfirmation: true,
    summary: `NoSignal link (${authority})`,
  };
}
