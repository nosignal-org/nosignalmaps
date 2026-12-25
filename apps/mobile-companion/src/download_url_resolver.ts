import type { BootstrapHttpMirror, RemoteCatalogPack } from './native_bridge';

export interface ResolvedHttpCandidate {
  tierLabel: string;
  url: string;
  idxUrl?: string;
}

export type OffLanDownloadTier = 'http_mirror' | 'iroh_p2p';

/**
 * Returns `true` if `rawUrl` targets loopback, RFC1918, IPv6 ULA/link-local, or `.local`/`.lan` LAN hosts.
 */
export function isLocalOrLanUrl(rawUrl: string): boolean {
  try {
    const u = new URL(rawUrl);
    let h = u.hostname.toLowerCase();
    if (h.startsWith('[') && h.endsWith(']') && h.length >= 2) {
      h = h.slice(1, -1);
    }
    const pct = h.indexOf('%');
    if (pct >= 0) {
      h = h.slice(0, pct);
    }
    if (
      h === 'localhost' ||
      h === '127.0.0.1' ||
      h === '::1' ||
      h === '::ffff:127.0.0.1' ||
      h.endsWith('.local') ||
      h.endsWith('.lan') ||
      h.endsWith('.home.arpa') ||
      /^10\./.test(h) ||
      /^192\.168\./.test(h) ||
      /^172\.(1[6-9]|2\d|3[01])\./.test(h)
    ) {
      return true;
    }
    if (h.includes(':')) {
      if (/^(fc|fd)[0-9a-f]{0,2}:/.test(h) || /^fe[89ab][0-9a-f]:/.test(h)) {
        return true;
      }
      if (h.startsWith('::ffff:')) {
        const mapped = h.slice('::ffff:'.length);
        return /^10\./.test(mapped) || /^192\.168\./.test(mapped) || /^172\.(1[6-9]|2\d|3[01])\./.test(mapped);
      }
    }
    return false;
  } catch {
    return false;
  }
}

/**
 * Validates that a candidate `.zim` or `.zim.idx` URL is an HTTP(S) URL and rejects
 * fabricated metadata-only paths such as `/catalog.json/downloads/...` or
 * `https://bootstrap.nosignalmaps.com/downloads/...` (bootstrap origin serves manifests only).
 */
export function isValidDownloadUrl(rawUrl: string | undefined | null): rawUrl is string {
  if (!rawUrl) return false;
  const trimmed = rawUrl.trim();
  if (!/^https?:\/\//i.test(trimmed)) return false;
  if (/catalog\.json\/downloads\//i.test(trimmed)) return false;
  try {
    const parsed = new URL(trimmed);
    const host = parsed.hostname.toLowerCase();
    if (host === 'bootstrap.nosignalmaps.com' && /^\/downloads\//i.test(parsed.pathname)) {
      return false;
    }
  } catch {
    return false;
  }
  return true;
}

function normalizeRelativeObjectPath(rawKey: string | undefined | null): string | undefined {
  if (!rawKey) return undefined;
  const cleaned = rawKey.trim().replace(/^\/+/, '');
  return cleaned.length > 0 ? cleaned : undefined;
}

/**
 * Resolves deduplicated public HTTP(S) download candidates for `pack`:
 * 1. Explicit non-LAN `pack.url` (with explicit `pack.idxUrl`, or `${pack.url}.idx` when `pack.sliceable` is true)
 * 2. Signed `httpMirrors` ordered by ascending `priority`, preferring nested `pack.r2Key` when present,
 *    then flat `${mirror.url}/${pack.filename}`.
 */
export function buildPublicHttpMirrorCandidates(
  pack: Pick<RemoteCatalogPack, 'filename' | 'url' | 'idxUrl' | 'r2Key' | 'sliceable'>,
  httpMirrors: readonly BootstrapHttpMirror[],
  seenUrls: Set<string> = new Set(),
): ResolvedHttpCandidate[] {
  const candidates: ResolvedHttpCandidate[] = [];
  const push = (tierLabel: string, url: string, idxUrl?: string) => {
    if (!isValidDownloadUrl(url) || seenUrls.has(url)) return;
    seenUrls.add(url);
    const cleanIdx = isValidDownloadUrl(idxUrl) ? idxUrl : undefined;
    candidates.push({ tierLabel, url, idxUrl: cleanIdx });
  };

  if (isValidDownloadUrl(pack.url) && !isLocalOrLanUrl(pack.url)) {
    const explicitIdx = isValidDownloadUrl(pack.idxUrl)
      ? pack.idxUrl
      : pack.idxUrl === null
        ? undefined
        : pack.sliceable
          ? `${pack.url}.idx`
          : undefined;
    push('Public Mirror', pack.url, explicitIdx);
  }

  const sortedMirrors = [...httpMirrors].sort((a, b) => a.priority - b.priority);
  const r2Key = normalizeRelativeObjectPath(pack.r2Key);
  for (const m of sortedMirrors) {
    const base = m.url.trim().replace(/\/+$/, '');
    if (!base) continue;
    const label = m.label || 'Public HTTP Mirror';
    if (r2Key) {
      push(
        label,
        `${base}/${r2Key}`,
        pack.idxUrl === null ? undefined : `${base}/${r2Key}.idx`,
      );
    }
    push(
      label,
      `${base}/${pack.filename}`,
      pack.idxUrl === null ? undefined : `${base}/${pack.filename}.idx`,
    );
  }

  return candidates;
}

/**
 * Returns `true` when `pack` can be area-sliced via HTTP 206 Range requests using either
 * an explicit `idxUrl` or `sliceable: true` combined with a valid mirror / public URL.
 */
export function packSupportsRangeSlice(
  pack: Pick<RemoteCatalogPack, 'filename' | 'url' | 'idxUrl' | 'r2Key' | 'sliceable'>,
  httpMirrors: readonly BootstrapHttpMirror[],
): boolean {
  if (isValidDownloadUrl(pack.idxUrl)) return true;
  if (pack.sliceable !== true) return false;
  if (isValidDownloadUrl(pack.url)) return true;
  return httpMirrors.some((m) => isValidDownloadUrl(m.url));
}

/**
 * Determines the off-LAN download transport order after Tier 1 LAN fails or is unavailable.
 * - Area slices always use HTTP 206 (`http_mirror`).
 * - Full-pack downloads prefer direct HTTPS R2 (`http_mirror`) when signed `http_mirrors` or an
 *   explicit public HTTPS `pack.url` is configured — avoiding cold-start Iroh relay stalls and
 *   Local Network permission prompts on iOS — while preserving Iroh P2P as automatic fallback.
 */
export function resolveOffLanDownloadOrder(params: {
  hasPublicHttpCandidates: boolean;
  hasMeshSeeds: boolean;
  hasBlake3Root: boolean;
  isRangeSlice: boolean;
}): OffLanDownloadTier[] {
  const { hasPublicHttpCandidates, hasMeshSeeds, hasBlake3Root, isRangeSlice } = params;
  const canP2p = !isRangeSlice && hasMeshSeeds && hasBlake3Root;
  const order: OffLanDownloadTier[] = [];
  if (hasPublicHttpCandidates) {
    order.push('http_mirror');
  }
  if (canP2p) {
    order.push('iroh_p2p');
  }
  return order;
}
