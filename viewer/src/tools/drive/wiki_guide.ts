/**
 * Offline Wikivoyage & Wikipedia discovery, lookup, sanitized reader extraction,
 * and Wikivoyage itinerary parser for the NoSignalMaps Driving UI.
 *
 * Strictly air-gapped: ZERO external requests. Every fetched URL, rewritten link,
 * image src, and iframe URL is enforced to match the current same-origin host.
 */

export type WikiSourceKind = 'wikivoyage' | 'wikipedia';

export type WikiResolutionMethod = 'explicit-tag' | 'direct-probe' | 'kiwix-suggest';

export type WikiSectionKey =
  | 'get-in'
  | 'see'
  | 'do'
  | 'eat'
  | 'sleep'
  | 'stay-safe'
  | 'understand'
  | 'get-around'
  | 'drink'
  | 'go-next'
  | 'other';

export interface WikiCatalogPack {
  id: string;
  kind: WikiSourceKind;
  title: string;
  language: string;
  contentBase: string;
  variantRank: number;
}

export interface WikiGuideSection {
  key: WikiSectionKey;
  heading: string;
  summaryText: string;
  sanitizedHtml: string;
}

export interface WikiGuideArticle {
  title: string;
  leadSummary: string;
  leadHtml: string;
  leadImageUrl: string | null;
  sections: WikiGuideSection[];
  articleUrl: string;
  sanitizedDocumentHtml: string;
  sourceKind: WikiSourceKind;
  zimId: string;
  resolutionMethod: WikiResolutionMethod;
  matchedPath: string;
}

export interface WikiLookupQuery {
  name: string;
  wikivoyage?: string;
  wikipedia?: string;
  tags?: Record<string, unknown>;
  tags_json?: string;
  regionHint?: string;
  language?: string;
}

export interface WikiItineraryStop {
  id: string;
  order: number;
  name: string;
  lat: number;
  lon: number;
  description: string;
  section: string;
  category: string;
  wikiTitle?: string;
}

export interface ParsedWikivoyageItinerary {
  title: string;
  summary: string;
  articleUrl: string | null;
  stops: WikiItineraryStop[];
}

export interface WikiGuideServiceOptions {
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  preferredLanguage?: string;
}

const CANONICAL_SECTION_MAP: ReadonlyArray<[RegExp, WikiSectionKey]> = [
  [/^get\s*in\b/i, 'get-in'],
  [/^see\b/i, 'see'],
  [/^do\b/i, 'do'],
  [/^eat\b/i, 'eat'],
  [/^sleep\b/i, 'sleep'],
  [/^stay\s*safe\b/i, 'stay-safe'],
  [/^understand\b/i, 'understand'],
  [/^get\s*around\b/i, 'get-around'],
  [/^drink\b/i, 'drink'],
  [/^go\s*next\b/i, 'go-next'],
];

const PRIORITY_WIKIVOYAGE_SECTION_ORDER: Readonly<Record<WikiSectionKey, number>> = {
  see: 1,
  do: 2,
  eat: 3,
  sleep: 4,
  'stay-safe': 5,
  'get-in': 6,
  understand: 7,
  'get-around': 8,
  drink: 9,
  'go-next': 10,
  other: 20,
};

const DANGEROUS_TAGS = new Set([
  'script',
  'style',
  'noscript',
  'iframe',
  'frame',
  'frameset',
  'object',
  'embed',
  'applet',
  'form',
  'input',
  'textarea',
  'select',
  'option',
  'button',
  'link',
  'meta',
  'base',
  'audio',
  'video',
  'source',
  'track',
  'svg',
  'math',
  'canvas',
  'template',
]);

const ALLOWED_TAGS = new Set([
  'p',
  'ul',
  'ol',
  'li',
  'dl',
  'dt',
  'dd',
  'b',
  'strong',
  'i',
  'em',
  'span',
  'small',
  'sub',
  'sup',
  'br',
  'h3',
  'h4',
  'h5',
  'blockquote',
  'figure',
  'figcaption',
  'img',
  'a',
  'table',
  'thead',
  'tbody',
  'tr',
  'th',
  'td',
  'div',
]);

const CHROME_SELECTORS = [
  '.mw-editsection',
  '.navbox',
  '.vertical-navbox',
  '.ambox',
  '.tmbox',
  '.cmbox',
  '.ombox',
  '.mbox-small',
  '.toc',
  '#toc',
  '.reference',
  'sup.reference',
  '.noprint',
  '.mw-empty-elt',
  '.catlinks',
  '.printfooter',
  '#mw-navigation',
  '#mw-head',
  '#mw-panel',
  '#footer',
  '.mw-jump-link',
  '.mw-indicators',
  '.sister-wikipedia',
  '.sister-project',
  '.listing-metadata',
  '.listing-sister-icons',
  '.geo-nondefault',
  '.mw-kartographer-map',
  '.mw-kartographer-container',
];

export const GENERIC_POI_TITLES: ReadonlySet<string> = new Set([
  'viewpoint',
  'trailhead',
  'trail head',
  'parking',
  'parking lot',
  'parking area',
  'picnic site',
  'picnic',
  'picnic area',
  'picnic table',
  'restroom',
  'restrooms',
  'toilet',
  'toilets',
  'campground',
  'campsite',
  'camp site',
  'water',
  'drinking water',
  'gate',
  'bridge',
  'ford',
  'bench',
  'information',
  'shelter',
  'peak',
  'summit',
  'unnamed',
]);

/**
 * Returns true when a POI title is a generic category-only label (e.g. "Viewpoint",
 * "Parking", "Toilets", "Peak") that should NOT trigger automatic Wikipedia/Wikivoyage
 * title/suggest fallback unless the POI carries an explicit `wikipedia`/`wikivoyage` tag.
 */
export function isGenericPoiTitle(rawTitle: string | null | undefined): boolean {
  if (!rawTitle) return true;
  const norm = rawTitle
    .trim()
    .toLowerCase()
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ');
  if (!norm) return true;
  return GENERIC_POI_TITLES.has(norm);
}

function getDefaultBaseUrl(): string {
  if (typeof window !== 'undefined' && window.location?.href && window.location.origin !== 'null') {
    return window.location.href;
  }
  return 'http://127.0.0.1/';
}

export function resolveSameOriginUrl(raw: string, baseUrl: string): URL | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (/^(javascript|vbscript|data|mailto|tel|geo):/i.test(trimmed)) {
    return null;
  }
  try {
    const base = new URL(baseUrl);
    const resolved = new URL(trimmed, base);
    if (resolved.protocol !== 'http:' && resolved.protocol !== 'https:') {
      return null;
    }
    if (resolved.origin !== base.origin) {
      return null;
    }
    return resolved;
  } catch {
    return null;
  }
}

function normalizeContentBase(raw: string, baseUrl: string): string | null {
  const u = resolveSameOriginUrl(raw, baseUrl);
  if (!u) return null;
  let path = u.pathname;
  if (/\/[^/]+\.(html?|xml|json|zim)$/i.test(path)) {
    path = path.replace(/\/[^/]+$/, '/');
  }
  if (!path.endsWith('/')) {
    path += '/';
  }
  u.pathname = path;
  u.search = '';
  u.hash = '';
  return u.href;
}

function deriveArchiveId(rawId: string | undefined, contentBase: string): string {
  const match = contentBase.match(/\/content\/([^/?#]+)/i);
  if (match && match[1]) {
    try {
      return decodeURIComponent(match[1]).replace(/\.zim$/i, '');
    } catch {
      return match[1].replace(/\.zim$/i, '');
    }
  }
  return (rawId ?? 'wiki')
    .trim()
    .replace(/\.zim$/i, '')
    .replace(/^.*\//, '');
}

function detectWikiKind(id: string, title?: string, filename?: string): WikiSourceKind | null {
  const joined = `${id} ${title ?? ''} ${filename ?? ''}`.toLowerCase();
  if (joined.includes('wikivoyage')) return 'wikivoyage';
  if (joined.includes('wikipedia')) return 'wikipedia';
  return null;
}

function detectLanguage(id: string, explicitLang?: string): string {
  if (explicitLang && /^[a-z]{2,3}(?:-[a-z]{2,4})?$/i.test(explicitLang.trim())) {
    return explicitLang.trim().toLowerCase().split('-')[0];
  }
  const m = id.toLowerCase().match(/(?:wikivoyage|wikipedia)[_-]([a-z]{2,3})(?:[_-]|$)/);
  if (m && m[1]) {
    return m[1];
  }
  return 'en';
}

function computeVariantRank(id: string): number {
  const low = id.toLowerCase();
  let score = 0;
  if (low.includes('_maxi')) score += 40;
  else if (low.includes('_all_')) score += 30;
  else if (low.includes('_nopic')) score += 20;
  else if (low.includes('_mini')) score += 10;
  if (low.includes('_top_')) score += 5;
  return score;
}

function normalizeWikiTitlePath(rawTitle: string): string {
  const cleaned = rawTitle
    .trim()
    .replace(/^\/+/, '')
    .replace(/^A\//, '')
    .replace(/#.*$/, '')
    .replace(/\s+/g, '_');
  if (!cleaned) return '';
  return cleaned
    .split('/')
    .map((seg) => encodeURIComponent(decodeURIComponentSafe(seg)))
    .join('/');
}

function decodeURIComponentSafe(s: string): string {
  try {
    return decodeURIComponent(s);
  } catch {
    return s;
  }
}

export function parseWikiTagValue(raw: string): { language?: string; title: string } | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  // Handle full same-origin path or URL if someone put one, or "en:Ouray,_Colorado"
  const langMatch = trimmed.match(/^([a-z]{2,3}):(.+)$/i);
  if (langMatch) {
    const title = langMatch[2].trim();
    if (!title) return null;
    return { language: langMatch[1].toLowerCase(), title };
  }
  return { title: trimmed };
}

function extractTagsFromQuery(query: WikiLookupQuery): { wikivoyage?: string; wikipedia?: string } {
  const out: { wikivoyage?: string; wikipedia?: string } = {};
  if (typeof query.wikivoyage === 'string' && query.wikivoyage.trim()) {
    out.wikivoyage = query.wikivoyage.trim();
  }
  if (typeof query.wikipedia === 'string' && query.wikipedia.trim()) {
    out.wikipedia = query.wikipedia.trim();
  }

  let parsedJson: Record<string, unknown> | null = null;
  if (typeof query.tags_json === 'string' && query.tags_json.trim().startsWith('{')) {
    try {
      const obj = JSON.parse(query.tags_json);
      if (obj && typeof obj === 'object') {
        parsedJson = obj as Record<string, unknown>;
      }
    } catch {
      parsedJson = null;
    }
  }

  const sources = [query.tags, parsedJson];
  for (const src of sources) {
    if (!src) continue;
    if (!out.wikivoyage) {
      const wv = src.wikivoyage ?? src['wiki:wikivoyage'];
      if (typeof wv === 'string' && wv.trim()) out.wikivoyage = wv.trim();
    }
    if (!out.wikipedia) {
      const wp = src.wikipedia ?? src['wiki:wikipedia'];
      if (typeof wp === 'string' && wp.trim()) out.wikipedia = wp.trim();
    }
  }
  return out;
}

export function cleanPlainText(raw: string): string {
  return raw
    .replace(/\[\s*(?:\d+|citation needed|edit|note\s*\d*)\s*\]/gi, '')
    .replace(/\(\s*listen\s*\)/gi, '')
    .replace(/\u00a0/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

export function extractLeadSentences(text: string, maxSentences = 2, maxChars = 320): string {
  const cleaned = cleanPlainText(text);
  if (!cleaned) return '';

  // Protect common abbreviations before splitting sentences.
  const protectedText = cleaned.replace(
    /\b(St|Mt|Ft|Dr|Mr|Mrs|Ms|Jr|Sr|U\.S|U\.K|No|Elev|Approx|Est|Ave|Blvd|Rd|Hwy|Rte|Co|Colo)\./gi,
    '$1\u0001',
  );
  const rawSentences = protectedText
    .split(/(?<=[.!?])\s+(?=[A-Z0-9"'(])/)
    .map((s) => s.replace(/\u0001/g, '.').trim())
    .filter((s) => s.length > 0);

  if (rawSentences.length === 0) {
    return cleaned.slice(0, maxChars).trim();
  }

  const chosen: string[] = [];
  let totalLen = 0;
  for (const sentence of rawSentences) {
    if (chosen.length >= maxSentences) break;
    if (chosen.length > 0 && totalLen + sentence.length + 1 > maxChars) break;
    chosen.push(sentence);
    totalLen += sentence.length + 1;
  }

  let result = chosen.join(' ');
  if (result.length > maxChars) {
    result = `${result.slice(0, maxChars - 1).trimEnd()}…`;
  }
  return result;
}

export function classifySectionHeading(heading: string): WikiSectionKey {
  const norm = heading.trim();
  for (const [pattern, key] of CANONICAL_SECTION_MAP) {
    if (pattern.test(norm)) return key;
  }
  return 'other';
}

function parseHtmlDocument(html: string): Document {
  if (typeof DOMParser !== 'undefined') {
    return new DOMParser().parseFromString(html, 'text/html');
  }
  throw new Error('DOMParser is unavailable in this runtime');
}

function isLikelyIconImage(img: HTMLImageElement): boolean {
  const alt = (img.getAttribute('alt') ?? '').toLowerCase();
  const src = (img.getAttribute('src') ?? '').toLowerCase();
  const cls = (img.getAttribute('class') ?? '').toLowerCase();
  const w = Number(img.getAttribute('width') ?? 0);
  const h = Number(img.getAttribute('height') ?? 0);
  if ((w > 0 && w < 48) || (h > 0 && h < 48)) return true;
  if (cls.includes('icon') || cls.includes('noviewer') || cls.includes('metadata')) return true;
  if (src.includes('icon') || src.includes('flag_of') || src.includes('ambox') || src.includes('wikimedia-logo')) {
    return true;
  }
  if (alt.includes('icon') || alt.includes('stub')) return true;
  return false;
}

function sanitizeNodeInto(
  node: Node,
  targetDoc: Document,
  articleUrl: string,
): Node | null {
  if (node.nodeType === Node.TEXT_NODE) {
    return targetDoc.createTextNode(node.textContent ?? '');
  }
  if (node.nodeType !== Node.ELEMENT_NODE) {
    return null;
  }
  const el = node as Element;
  const tag = el.tagName.toLowerCase();

  if (DANGEROUS_TAGS.has(tag)) {
    return null;
  }

  if (tag === 'img') {
    const rawSrc = el.getAttribute('src') ?? el.getAttribute('data-src') ?? '';
    const safeUrl = resolveSameOriginUrl(rawSrc, articleUrl);
    if (!safeUrl) {
      return null;
    }
    const cleanImg = targetDoc.createElement('img');
    cleanImg.setAttribute('src', safeUrl.href);
    const alt = el.getAttribute('alt')?.trim();
    if (alt) cleanImg.setAttribute('alt', alt);
    cleanImg.setAttribute('loading', 'lazy');
    cleanImg.setAttribute('referrerpolicy', 'no-referrer');
    return cleanImg;
  }

  if (tag === 'a') {
    const rawHref = (el.getAttribute('href') ?? '').trim();
    const frag = targetDoc.createDocumentFragment();
    for (const child of Array.from(el.childNodes)) {
      const cleanChild = sanitizeNodeInto(child, targetDoc, articleUrl);
      if (cleanChild) frag.appendChild(cleanChild);
    }

    if (rawHref.startsWith('#')) {
      const cleanA = targetDoc.createElement('a');
      cleanA.setAttribute('href', rawHref);
      cleanA.appendChild(frag);
      return cleanA;
    }

    const safeHref = resolveSameOriginUrl(rawHref, articleUrl);
    if (safeHref) {
      const cleanA = targetDoc.createElement('a');
      cleanA.setAttribute('href', safeHref.href);
      cleanA.setAttribute('data-wiki-href', safeHref.href);
      cleanA.setAttribute('referrerpolicy', 'no-referrer');
      cleanA.appendChild(frag);
      return cleanA;
    }

    // External or unsafe href -> demote to plain span (zero external URLs!)
    const span = targetDoc.createElement('span');
    span.setAttribute('data-external-stripped', 'true');
    span.appendChild(frag);
    return span;
  }

  if (!ALLOWED_TAGS.has(tag)) {
    const frag = targetDoc.createDocumentFragment();
    for (const child of Array.from(el.childNodes)) {
      const cleanChild = sanitizeNodeInto(child, targetDoc, articleUrl);
      if (cleanChild) frag.appendChild(cleanChild);
    }
    return frag;
  }

  const cleanEl = targetDoc.createElement(tag);
  if (tag === 'td' || tag === 'th') {
    const colspan = el.getAttribute('colspan');
    const rowspan = el.getAttribute('rowspan');
    if (colspan && /^\d+$/.test(colspan)) cleanEl.setAttribute('colspan', colspan);
    if (rowspan && /^\d+$/.test(rowspan)) cleanEl.setAttribute('rowspan', rowspan);
  }
  const titleAttr = el.getAttribute('title');
  if (titleAttr && !/^https?:/i.test(titleAttr.trim())) {
    cleanEl.setAttribute('title', titleAttr);
  }

  for (const child of Array.from(el.childNodes)) {
    const cleanChild = sanitizeNodeInto(child, targetDoc, articleUrl);
    if (cleanChild) cleanEl.appendChild(cleanChild);
  }
  return cleanEl;
}

export function sanitizeWikiNodesToHtml(nodes: Iterable<Node>, articleUrl: string): string {
  const outDoc = parseHtmlDocument('<!doctype html><html><body></body></html>');
  const wrapper = outDoc.createElement('div');
  for (const node of nodes) {
    const clean = sanitizeNodeInto(node, outDoc, articleUrl);
    if (clean) wrapper.appendChild(clean);
  }
  return wrapper.innerHTML.trim();
}

export function sanitizeWikiHtml(rawHtml: string, articleUrl: string): string {
  const doc = parseHtmlDocument(rawHtml);
  for (const sel of CHROME_SELECTORS) {
    doc.querySelectorAll(sel).forEach((el) => el.remove());
  }
  return sanitizeWikiNodesToHtml(Array.from(doc.body.childNodes), articleUrl);
}

function escapeAttr(raw: string): string {
  return raw.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/**
 * Build a strictly air-gapped full HTML document for the sandboxed `<iframe>` Full Offline Article
 * view: strips all scripts, event handlers, and external URLs, and pins `<base>` + same-origin CSP.
 */
export function buildSandboxedArticleDocument(rawHtml: string, articleUrl: string, title: string): string {
  const doc = parseHtmlDocument(rawHtml);
  for (const tag of DANGEROUS_TAGS) {
    doc.querySelectorAll(tag).forEach((el) => el.remove());
  }
  for (const sel of CHROME_SELECTORS) {
    doc.querySelectorAll(sel).forEach((el) => el.remove());
  }
  const safeBody = sanitizeWikiNodesToHtml(Array.from(doc.body.childNodes), articleUrl);
  const safeTitle = escapeAttr(title);
  const safeBase = escapeAttr(articleUrl);
  return (
    `<!doctype html><html lang="en"><head><meta charset="utf-8">` +
    `<meta http-equiv="Content-Security-Policy" content="default-src 'self' 'unsafe-inline'; script-src 'none'; img-src 'self' data:; style-src 'self' 'unsafe-inline';">` +
    `<base href="${safeBase}">` +
    `<title>${safeTitle}</title>` +
    `<style>body{margin:0;padding:14px 16px;font:14px/1.55 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;color:#181d1a;background:#faf8f2;overflow-wrap:anywhere;}img{max-width:100%;height:auto;border-radius:6px;}h1,h2,h3{margin:14px 0 6px;line-height:1.25;}a{color:#b34a1c;}</style>` +
    `</head><body><h1>${safeTitle}</h1>${safeBody}</body></html>`
  );
}

function getContentRoot(doc: Document): Element {
  return (
    doc.querySelector('.mw-parser-output') ??
    doc.querySelector('#mw-content-text') ??
    doc.querySelector('#bodyContent') ??
    doc.querySelector('article') ??
    doc.querySelector('main') ??
    doc.body
  );
}

function extractLeadImageUrl(doc: Document, articleUrl: string): string | null {
  const root = getContentRoot(doc);
  const candidates = [
    ...Array.from(root.querySelectorAll<HTMLImageElement>('.wpb-banner-image img, .pagebanner img, .infobox img, figure img, .thumb img')),
    ...Array.from(root.querySelectorAll<HTMLImageElement>('img')),
  ];
  const seen = new Set<HTMLImageElement>();
  for (const img of candidates) {
    if (seen.has(img)) continue;
    seen.add(img);
    if (isLikelyIconImage(img)) continue;
    const rawSrc = img.getAttribute('src') ?? img.getAttribute('data-src') ?? '';
    const safeUrl = resolveSameOriginUrl(rawSrc, articleUrl);
    if (safeUrl) {
      return safeUrl.href;
    }
  }
  return null;
}

interface RawExtractedSection {
  heading: string;
  nodes: Element[];
}

function extractSectionsFromRoot(root: Element): { leadNodes: Element[]; rawSections: RawExtractedSection[] } {
  const leadNodes: Element[] = [];
  const rawSections: RawExtractedSection[] = [];

  // Pattern 1: Modern Kiwix/Parsoid `<section>` or `<details>` wrapping `<h2>`
  const topSections = Array.from(root.children).filter(
    (ch) => ch.tagName.toLowerCase() === 'section' || ch.tagName.toLowerCase() === 'details',
  );
  if (topSections.length >= 2) {
    for (const sec of topSections) {
      const h2 = sec.querySelector(':scope > h2, :scope > summary > h2, :scope > summary');
      const headingText = h2 ? cleanPlainText(h2.textContent ?? '') : '';
      const contentChildren = Array.from(sec.children).filter(
        (ch) => ch !== h2 && ch.tagName.toLowerCase() !== 'summary' && ch.tagName.toLowerCase() !== 'h2',
      );
      if (!headingText) {
        leadNodes.push(...contentChildren);
      } else {
        rawSections.push({ heading: headingText, nodes: contentChildren });
      }
    }
    if (leadNodes.length > 0 || rawSections.length > 0) {
      return { leadNodes, rawSections };
    }
  }

  // Pattern 2: Classic MediaWiki flat siblings separated by `<h2>`
  let current: RawExtractedSection | null = null;
  for (const child of Array.from(root.children)) {
    const tag = child.tagName.toLowerCase();
    if (tag === 'h2') {
      const headingText = cleanPlainText(
        child.querySelector('.mw-headline')?.textContent ?? child.textContent ?? '',
      );
      if (headingText) {
        current = { heading: headingText, nodes: [] };
        rawSections.push(current);
      }
      continue;
    }
    if (current) {
      current.nodes.push(child);
    } else {
      leadNodes.push(child);
    }
  }

  return { leadNodes, rawSections };
}

export function extractReaderArticleFromHtml(
  rawHtml: string,
  meta: {
    articleUrl: string;
    fallbackTitle: string;
    sourceKind: WikiSourceKind;
    zimId: string;
    resolutionMethod: WikiResolutionMethod;
    matchedPath: string;
  },
): WikiGuideArticle {
  const doc = parseHtmlDocument(rawHtml);

  // Capture lead image before removing optional wrapper chrome
  const leadImageUrl = extractLeadImageUrl(doc, meta.articleUrl);

  // Strip scripts, styles, and wiki navigation chrome
  for (const tag of DANGEROUS_TAGS) {
    doc.querySelectorAll(tag).forEach((el) => el.remove());
  }
  for (const sel of CHROME_SELECTORS) {
    doc.querySelectorAll(sel).forEach((el) => el.remove());
  }

  const rawTitle =
    doc.querySelector('#firstHeading')?.textContent ??
    doc.querySelector('h1')?.textContent ??
    doc.querySelector('title')?.textContent?.replace(/\s*[-–—]\s*(Wikivoyage|Wikipedia).*$/i, '') ??
    meta.fallbackTitle;
  const title = cleanPlainText(rawTitle) || meta.fallbackTitle;

  const root = getContentRoot(doc);
  const { leadNodes, rawSections } = extractSectionsFromRoot(root);

  const leadParagraphs: Element[] = [];
  for (const el of leadNodes) {
    const tag = el.tagName.toLowerCase();
    if (el.matches('.infobox, .thumb, .pagebanner, .wpb-banner-image, #coordinates, .coordinates, .hatnote, table')) {
      continue;
    }
    if (tag === 'p') {
      const txt = cleanPlainText(el.textContent ?? '');
      if (txt.length >= 20) {
        leadParagraphs.push(el);
      }
    } else {
      el.querySelectorAll('p').forEach((p) => {
        if (p.closest('.infobox, .thumb, table, .hatnote')) return;
        const txt = cleanPlainText(p.textContent ?? '');
        if (txt.length >= 20) leadParagraphs.push(p);
      });
    }
    if (leadParagraphs.length >= 2) break;
  }

  const leadTextCombined = leadParagraphs.map((p) => cleanPlainText(p.textContent ?? '')).join(' ');
  const leadSummary =
    extractLeadSentences(leadTextCombined, 2, 320) ||
    extractLeadSentences(cleanPlainText(root.textContent ?? ''), 2, 320) ||
    title;

  const leadHtml = sanitizeWikiNodesToHtml(leadParagraphs.slice(0, 2), meta.articleUrl);

  const sections: WikiGuideSection[] = [];
  for (const rawSec of rawSections) {
    const key = classifySectionHeading(rawSec.heading);
    if (/^(references|external links|see also|notes|bibliography|further reading)$/i.test(rawSec.heading)) {
      continue;
    }
    const sanitizedHtml = sanitizeWikiNodesToHtml(rawSec.nodes, meta.articleUrl);
    const plain = cleanPlainText(rawSec.nodes.map((n) => n.textContent ?? '').join(' '));
    if (!plain && !sanitizedHtml) continue;
    sections.push({
      key,
      heading: rawSec.heading,
      summaryText: extractLeadSentences(plain, 2, 260),
      sanitizedHtml,
    });
  }

  if (meta.sourceKind === 'wikivoyage') {
    sections.sort((a, b) => {
      const pa = PRIORITY_WIKIVOYAGE_SECTION_ORDER[a.key] ?? 20;
      const pb = PRIORITY_WIKIVOYAGE_SECTION_ORDER[b.key] ?? 20;
      return pa - pb;
    });
  }

  const sanitizedDocumentHtml = buildSandboxedArticleDocument(rawHtml, meta.articleUrl, title);

  return {
    title,
    leadSummary,
    leadHtml,
    leadImageUrl,
    sections,
    articleUrl: meta.articleUrl,
    sanitizedDocumentHtml,
    sourceKind: meta.sourceKind,
    zimId: meta.zimId,
    resolutionMethod: meta.resolutionMethod,
    matchedPath: meta.matchedPath,
  };
}

// ---------------------------------------------------------------------------
// Wikivoyage Itinerary Parser
// ---------------------------------------------------------------------------

function isValidLatLon(lat: number, lon: number): boolean {
  return (
    Number.isFinite(lat) &&
    Number.isFinite(lon) &&
    lat >= -90 &&
    lat <= 90 &&
    lon >= -180 &&
    lon <= 180 &&
    !(lat === 0 && lon === 0)
  );
}

function parseGeoText(raw: string): { lat: number; lon: number } | null {
  const s = raw.trim();
  if (!s) return null;

  // Format 1: "38.0228; -107.6714" or "38.0228, -107.6714"
  const dec = s.match(/(-?\d{1,2}(?:\.\d+)?)\s*[;,]\s*(-?\d{1,3}(?:\.\d+)?)/);
  if (dec) {
    const lat = Number(dec[1]);
    const lon = Number(dec[2]);
    if (isValidLatLon(lat, lon)) return { lat, lon };
  }

  // Format 2: "38.0228° N, 107.6714° W"
  const hemi = s.match(/(\d{1,2}(?:\.\d+)?)\s*°?\s*([NS])\s*[,;]?\s*(\d{1,3}(?:\.\d+)?)\s*°?\s*([EW])/i);
  if (hemi) {
    let lat = Number(hemi[1]);
    let lon = Number(hemi[3]);
    if (hemi[2].toUpperCase() === 'S') lat = -lat;
    if (hemi[4].toUpperCase() === 'W') lon = -lon;
    if (isValidLatLon(lat, lon)) return { lat, lon };
  }

  return null;
}

function extractCoordsFromElement(el: Element): { lat: number; lon: number } | null {
  // 1. Explicit data-lat / data-lon attributes on self or descendant
  const latLonTarget =
    el.hasAttribute('data-lat') && el.hasAttribute('data-lon')
      ? el
      : el.querySelector('[data-lat][data-lon], [data-latitude][data-longitude]');
  if (latLonTarget) {
    const lat = Number(latLonTarget.getAttribute('data-lat') ?? latLonTarget.getAttribute('data-latitude'));
    const lon = Number(latLonTarget.getAttribute('data-lon') ?? latLonTarget.getAttribute('data-longitude'));
    if (isValidLatLon(lat, lon)) return { lat, lon };
  }

  // 2. Microformat `<span class="geo">`
  const geoEl = el.matches('.geo') ? el : el.querySelector('.geo');
  if (geoEl) {
    const latEl = geoEl.querySelector('.latitude');
    const lonEl = geoEl.querySelector('.longitude');
    if (latEl && lonEl) {
      const lat = Number((latEl.textContent ?? '').trim());
      const lon = Number((lonEl.textContent ?? '').trim());
      if (isValidLatLon(lat, lon)) return { lat, lon };
    }
    const parsed = parseGeoText(geoEl.textContent ?? '');
    if (parsed) return parsed;
  }

  // 3. `geo:` URI link
  const geoLink = el.matches('a[href^="geo:"]') ? el : el.querySelector('a[href^="geo:"]');
  if (geoLink) {
    const href = (geoLink.getAttribute('href') ?? '').replace(/^geo:/i, '').split(';')[0];
    const parsed = parseGeoText(href);
    if (parsed) return parsed;
  }

  return null;
}

function inferStopCategory(el: Element, section: string): string {
  const cls = (el.getAttribute('class') ?? '').toLowerCase();
  if (cls.includes('listing-sleep') || /^sleep/i.test(section)) return 'campgrounds';
  if (cls.includes('listing-eat') || cls.includes('listing-drink')) return 'towns';
  if (cls.includes('listing-do') || /trail|pass|hike|4x4/i.test(el.textContent ?? '')) return 'trailheads';
  return 'landmarks';
}

function haversineMeters(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const R = 6371000;
  const toRad = Math.PI / 180;
  const dLat = (lat2 - lat1) * toRad;
  const dLon = (lon2 - lon1) * toRad;
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(lat1 * toRad) * Math.cos(lat2 * toRad) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function findNearestSectionHeading(el: Element): string {
  const parentSec = el.closest('section, details');
  if (parentSec) {
    const h = parentSec.querySelector(':scope > h2, :scope > h3, :scope > summary');
    const txt = cleanPlainText(h?.textContent ?? '');
    if (txt) return txt;
  }
  let cur: Element | null = el;
  while (cur) {
    let prev = cur.previousElementSibling;
    while (prev) {
      const tag = prev.tagName.toLowerCase();
      if (tag === 'h2' || tag === 'h3' || tag === 'h4') {
        const txt = cleanPlainText(
          prev.querySelector('.mw-headline')?.textContent ?? prev.textContent ?? '',
        );
        if (txt) return txt;
      }
      prev = prev.previousElementSibling;
    }
    cur = cur.parentElement;
  }
  return 'Route';
}

function extractStopNameAndWiki(container: Element, fallbackHeading: string): { name: string; wikiTitle?: string } {
  const explicitNameEl = container.querySelector('.listing-name, .fn, b, strong');
  if (explicitNameEl) {
    const name = cleanPlainText(explicitNameEl.textContent ?? '').replace(/[:—–-]\s*$/, '').trim();
    const link = explicitNameEl.querySelector('a') ?? (explicitNameEl.tagName.toLowerCase() === 'a' ? explicitNameEl : null);
    const wikiTitle = link?.getAttribute('title')?.trim() || undefined;
    if (name && name.length >= 2) {
      return { name, wikiTitle };
    }
  }
  const firstLink = container.querySelector('a[title], a[href]');
  if (firstLink && !firstLink.matches('.listing-coordinates a, .geo a') && !firstLink.closest('.geo, .listing-coordinates')) {
    const name = cleanPlainText(firstLink.textContent ?? '');
    const wikiTitle = firstLink.getAttribute('title')?.trim() || undefined;
    if (name && name.length >= 2) {
      return { name, wikiTitle };
    }
  }
  return { name: fallbackHeading || 'Tour Stop' };
}

function extractStopDescription(container: Element, stopName: string): string {
  const contentEl = container.querySelector('.listing-content, .note, .description');
  if (contentEl) {
    const text = extractLeadSentences(contentEl.textContent ?? '', 2, 240);
    if (text) return text;
  }
  const clone = container.cloneNode(true) as Element;
  clone.querySelectorAll('.geo, .listing-coordinates, .listing-metadata, .mw-editsection').forEach((n) => n.remove());
  let text = cleanPlainText(clone.textContent ?? '');
  if (stopName && text.toLowerCase().startsWith(stopName.toLowerCase())) {
    text = text.slice(stopName.length).replace(/^[\s:–—,-]+/, '').trim();
  }
  return extractLeadSentences(text, 2, 240);
}

/**
 * Parse a Wikivoyage itinerary article (e.g. *San Juan Skyway*, *Alpine Loop*)
 * into an ordered list of geocoded Tour stops ready for multi-stop routing and
 * proximity audio narration.
 */
export function parseWikivoyageItinerary(
  htmlOrDoc: string | Document,
  options?: { articleUrl?: string | null; title?: string },
): ParsedWikivoyageItinerary {
  const doc = typeof htmlOrDoc === 'string' ? parseHtmlDocument(htmlOrDoc) : htmlOrDoc.cloneNode(true) as Document;
  for (const tag of DANGEROUS_TAGS) {
    doc.querySelectorAll(tag).forEach((el) => el.remove());
  }

  const rawTitle =
    options?.title ??
    doc.querySelector('#firstHeading')?.textContent ??
    doc.querySelector('h1')?.textContent ??
    doc.querySelector('title')?.textContent?.replace(/\s*[-–—]\s*(Wikivoyage|Wikipedia).*$/i, '') ??
    'Wikivoyage Itinerary';
  const title = cleanPlainText(rawTitle) || 'Wikivoyage Itinerary';

  const root = getContentRoot(doc);
  const firstP = Array.from(root.querySelectorAll('p')).find(
    (p) => !p.closest('.infobox, .hatnote, #coordinates') && cleanPlainText(p.textContent ?? '').length >= 25,
  );
  const summary = firstP ? extractLeadSentences(firstP.textContent ?? '', 2, 280) : '';

  // Find candidate stop containers in exact document order
  const rawTriggers = Array.from(
    root.querySelectorAll('.vcard, [data-lat][data-lon], [data-latitude][data-longitude], .geo, a[href^="geo:"]'),
  );

  const visitedContainers = new Set<Element>();
  const stops: WikiItineraryStop[] = [];

  for (const trigger of rawTriggers) {
    // Skip page-level header coordinate banner (e.g. `#coordinates`)
    if (trigger.closest('#coordinates, .mw-indicators, .navbox, .geo-nondefault')) {
      continue;
    }
    const container =
      trigger.closest('.vcard') ??
      trigger.closest('li') ??
      trigger.closest('tr') ??
      trigger.closest('p') ??
      trigger;

    if (visitedContainers.has(container)) continue;
    visitedContainers.add(container);

    const coords = extractCoordsFromElement(container) ?? extractCoordsFromElement(trigger);
    if (!coords) continue;

    const section = findNearestSectionHeading(container);
    const { name, wikiTitle } = extractStopNameAndWiki(container, section);
    const description = extractStopDescription(container, name);
    const category = inferStopCategory(container, section);

    // Deduplicate consecutive identical/near-identical stops (< 25 m and same normalized name)
    const prev = stops[stops.length - 1];
    if (
      prev &&
      prev.name.toLowerCase() === name.toLowerCase() &&
      haversineMeters(prev.lat, prev.lon, coords.lat, coords.lon) < 25
    ) {
      continue;
    }

    const order = stops.length + 1;
    const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || `stop-${order}`;
    stops.push({
      id: `wv-stop-${order}-${slug}`,
      order,
      name,
      lat: Number(coords.lat.toFixed(6)),
      lon: Number(coords.lon.toFixed(6)),
      description,
      section,
      category,
      ...(wikiTitle ? { wikiTitle } : {}),
    });
  }

  return {
    title,
    summary,
    articleUrl: options?.articleUrl ?? null,
    stops,
  };
}

// ---------------------------------------------------------------------------
// Same-origin WikiGuideService
// ---------------------------------------------------------------------------

interface KiwixSuggestEntry {
  value?: string;
  label?: string;
  path?: string;
  url?: string;
  kind?: string;
}

export class WikiGuideService {
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private readonly preferredLanguage: string;
  private packs: WikiCatalogPack[] = [];
  private discovered = false;
  private readonly articleCache = new Map<string, WikiGuideArticle | null>();

  constructor(options: WikiGuideServiceOptions = {}) {
    this.baseUrl = options.baseUrl ?? getDefaultBaseUrl();
    this.fetchImpl = options.fetchImpl ?? ((input, init) => globalThis.fetch(input, init));
    this.preferredLanguage = (options.preferredLanguage ?? 'en').toLowerCase();
  }

  public getPacks(): WikiCatalogPack[] {
    return [...this.packs];
  }

  public setPacks(packs: WikiCatalogPack[]): void {
    this.packs = this.sortPacks(packs);
    this.discovered = true;
  }

  public async discover(
    endpoints: readonly string[] = ['/api/catalog.json', '/catalog/v2/entries'],
  ): Promise<WikiCatalogPack[]> {
    const byId = new Map<string, WikiCatalogPack>();

    for (const ep of endpoints) {
      const url = resolveSameOriginUrl(ep, this.baseUrl);
      if (!url) continue;
      if (url.pathname === '/catalog/v2/entries' && !url.search) {
        url.search = '?count=100';
      }
      try {
        const resp = await this.fetchImpl(url.href);
        if (!resp.ok) continue;
        const ctype = (resp.headers.get('content-type') ?? '').toLowerCase();
        const text = await resp.text();
        const found =
          ctype.includes('xml') || text.trimStart().startsWith('<')
            ? this.parseOpdsXml(text)
            : this.parseJsonCatalog(text);
        for (const pack of found) {
          if (!byId.has(pack.id)) {
            byId.set(pack.id, pack);
          }
        }
      } catch {
        // Ignore unavailable optional catalog endpoint
      }
    }

    this.packs = this.sortPacks(Array.from(byId.values()));
    this.discovered = true;
    return this.getPacks();
  }

  private sortPacks(packs: WikiCatalogPack[]): WikiCatalogPack[] {
    return [...packs].sort((a, b) => {
      // Wikivoyage first, then Wikipedia
      if (a.kind !== b.kind) return a.kind === 'wikivoyage' ? -1 : 1;
      // Preferred language first
      const aLang = a.language === this.preferredLanguage ? 0 : 1;
      const bLang = b.language === this.preferredLanguage ? 0 : 1;
      if (aLang !== bLang) return aLang - bLang;
      // Higher variant rank first (maxi > all > nopic > mini)
      if (a.variantRank !== b.variantRank) return b.variantRank - a.variantRank;
      return b.id.localeCompare(a.id);
    });
  }

  private parseJsonCatalog(rawText: string): WikiCatalogPack[] {
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(rawText) as Record<string, unknown>;
    } catch {
      return [];
    }
    const items = Array.isArray(parsed.packs)
      ? parsed.packs
      : Array.isArray(parsed.entries)
        ? parsed.entries
        : Array.isArray(parsed.books)
          ? parsed.books
          : [];

    const out: WikiCatalogPack[] = [];
    for (const item of items) {
      if (!item || typeof item !== 'object') continue;
      const p = item as Record<string, unknown>;
      const filename = typeof p.filename === 'string' ? p.filename.trim() : undefined;
      const title = typeof p.title === 'string' ? p.title.trim() : undefined;
      const rawId =
        typeof p.id === 'string' && p.id.trim()
          ? p.id.trim()
          : typeof p.name === 'string' && p.name.trim()
            ? p.name.trim()
            : filename?.replace(/\.zim$/i, '');

      const rawBase =
        typeof p.content_base === 'string' && p.content_base.trim()
          ? p.content_base.trim()
          : typeof p.contentBase === 'string' && p.contentBase.trim()
            ? p.contentBase.trim()
            : rawId
              ? `/content/${rawId}/`
              : null;
      if (!rawBase) continue;

      const contentBase = normalizeContentBase(rawBase, this.baseUrl);
      if (!contentBase) continue;

      const id = deriveArchiveId(rawId, contentBase);
      const kind = detectWikiKind(id, title, filename);
      if (!kind) continue;

      const lang = detectLanguage(id, typeof p.language === 'string' ? p.language : undefined);
      out.push({
        id,
        kind,
        title: title || id,
        language: lang,
        contentBase,
        variantRank: computeVariantRank(id),
      });
    }
    return out;
  }

  private parseOpdsXml(rawXml: string): WikiCatalogPack[] {
    if (typeof DOMParser === 'undefined') return [];
    const doc = new DOMParser().parseFromString(rawXml, 'application/xml');
    if (doc.documentElement?.localName === 'parsererror') return [];

    const out: WikiCatalogPack[] = [];
    const entries = Array.from(doc.getElementsByTagName('*')).filter((el) => el.localName === 'entry');
    for (const entryEl of entries) {
      let idText = '';
      let titleText = '';
      let nameText = '';
      let langText = '';
      const links: Array<{ href: string; type: string; rel: string }> = [];

      for (const ch of Array.from(entryEl.children)) {
        if (ch.localName === 'id') idText = (ch.textContent ?? '').trim();
        else if (ch.localName === 'title') titleText = (ch.textContent ?? '').trim();
        else if (ch.localName === 'name') nameText = (ch.textContent ?? '').trim();
        else if (ch.localName === 'language') langText = (ch.textContent ?? '').trim();
        else if (ch.localName === 'link') {
          const href = ch.getAttribute('href')?.trim() ?? '';
          if (href) {
            links.push({
              href,
              type: (ch.getAttribute('type') ?? '').toLowerCase(),
              rel: (ch.getAttribute('rel') ?? '').toLowerCase(),
            });
          }
        }
      }

      const contentLink =
        links.find((l) => l.type.includes('html') && !l.rel.includes('acquisition')) ??
        links.find((l) => l.href.includes('/content/')) ??
        links[0];
      if (!contentLink) continue;

      const contentBase = normalizeContentBase(contentLink.href, this.baseUrl);
      if (!contentBase) continue;

      const id = deriveArchiveId(nameText || idText, contentBase);
      const kind = detectWikiKind(id, titleText || nameText);
      if (!kind) continue;

      out.push({
        id,
        kind,
        title: titleText || nameText || id,
        language: detectLanguage(id, langText),
        contentBase,
        variantRank: computeVariantRank(id),
      });
    }
    return out;
  }

  private packsFor(kind: WikiSourceKind, language?: string): WikiCatalogPack[] {
    const filtered = this.packs.filter((p) => p.kind === kind);
    if (!language) return filtered;
    const langLow = language.toLowerCase();
    const exact = filtered.filter((p) => p.language === langLow);
    return exact.length > 0 ? exact : filtered;
  }

  private async fetchHtmlIfOk(
    pack: WikiCatalogPack,
    relPath: string,
  ): Promise<{ html: string; url: string; matchedPath: string } | null> {
    const cleanRel = relPath.replace(/^\/+/, '');
    const targetUrl = resolveSameOriginUrl(cleanRel, pack.contentBase);
    if (!targetUrl) return null;

    try {
      const resp = await this.fetchImpl(targetUrl.href, {
        headers: { Accept: 'text/html,application/xhtml+xml' },
      });
      if (!resp.ok) return null;
      const ctype = (resp.headers.get('content-type') ?? '').toLowerCase();
      if (ctype && !ctype.includes('html') && !ctype.includes('xml') && !ctype.includes('text/plain')) {
        return null;
      }
      const html = await resp.text();
      if (!html || html.trim().length < 20) return null;
      return { html, url: targetUrl.href, matchedPath: cleanRel };
    } catch {
      return null;
    }
  }

  private async probeTitleInPack(
    pack: WikiCatalogPack,
    rawTitle: string,
  ): Promise<{ html: string; url: string; matchedPath: string } | null> {
    const encoded = normalizeWikiTitlePath(rawTitle);
    if (!encoded) return null;
    const paths = [`A/${encoded}`, encoded];
    for (const p of paths) {
      const hit = await this.fetchHtmlIfOk(pack, p);
      if (hit) return hit;
    }
    return null;
  }

  private async suggestInPack(
    pack: WikiCatalogPack,
    term: string,
  ): Promise<{ html: string; url: string; matchedPath: string } | null> {
    const q = term.trim();
    if (!q) return null;
    const suggestUrl = resolveSameOriginUrl(
      `/suggest?content=${encodeURIComponent(pack.id)}&term=${encodeURIComponent(q)}`,
      this.baseUrl,
    );
    if (!suggestUrl) return null;

    try {
      const resp = await this.fetchImpl(suggestUrl.href, {
        headers: { Accept: 'application/json' },
      });
      if (!resp.ok) return null;
      const suggestions = (await resp.json()) as unknown;
      if (!Array.isArray(suggestions) || suggestions.length === 0) return null;

      const qLow = q.toLowerCase();
      const ranked = (suggestions as KiwixSuggestEntry[])
        .filter((s) => s && typeof s === 'object' && (s.path || s.url || s.value))
        .map((s) => {
          const label = String(s.value ?? s.label ?? '').trim();
          const low = label.toLowerCase();
          let score = 0;
          if (low === qLow) score += 100;
          else if (low.startsWith(qLow)) score += 60;
          else if (low.includes(qLow)) score += 35;
          if (low.includes('(disambiguation)')) score -= 50;
          return { entry: s, score };
        })
        .sort((a, b) => b.score - a.score);

      for (const { entry } of ranked.slice(0, 3)) {
        const candidatePath =
          typeof entry.path === 'string' && entry.path.trim()
            ? entry.path.trim()
            : typeof entry.url === 'string' && entry.url.trim()
              ? entry.url.trim().replace(new RegExp(`^/content/${pack.id}/`, 'i'), '')
              : entry.value
                ? `A/${normalizeWikiTitlePath(entry.value)}`
                : '';
        if (!candidatePath) continue;
        const hit = await this.fetchHtmlIfOk(pack, candidatePath);
        if (hit) return hit;
      }
    } catch {
      // Ignore unavailable /suggest endpoint
    }
    return null;
  }

  /**
   * Resolve an offline Wikivoyage/Wikipedia article in strict priority order:
   *  a) Explicit `wikivoyage` / `wikipedia` tag on POI properties
   *  b) Direct same-origin probe `/content/<wikivoyage-id>/A/<Title>` -> fallback `/content/<wikipedia-id>/A/<Title>`
   *  c) Same-origin Kiwix `/suggest?content=<id>&term=<query>` fuzzy lookup fallback
   */
  public async resolveForPoi(query: WikiLookupQuery): Promise<WikiGuideArticle | null> {
    if (!this.discovered) {
      await this.discover();
    }
    if (this.packs.length === 0) return null;

    const tags = extractTagsFromQuery(query);
    const cacheKey = JSON.stringify({
      n: query.name.trim().toLowerCase(),
      wv: tags.wikivoyage ?? '',
      wp: tags.wikipedia ?? '',
      r: query.regionHint ?? '',
      l: query.language ?? '',
    });
    if (this.articleCache.has(cacheKey)) {
      return this.articleCache.get(cacheKey) ?? null;
    }

    const lang = query.language ?? this.preferredLanguage;

    // Priority (a): Explicit `wikivoyage` / `wikipedia` tag
    if (tags.wikivoyage) {
      const parsed = parseWikiTagValue(tags.wikivoyage);
      if (parsed) {
        for (const pack of this.packsFor('wikivoyage', parsed.language ?? lang)) {
          const hit = await this.probeTitleInPack(pack, parsed.title);
          if (hit) {
            const article = extractReaderArticleFromHtml(hit.html, {
              articleUrl: hit.url,
              fallbackTitle: query.name || parsed.title,
              sourceKind: 'wikivoyage',
              zimId: pack.id,
              resolutionMethod: 'explicit-tag',
              matchedPath: hit.matchedPath,
            });
            this.articleCache.set(cacheKey, article);
            return article;
          }
        }
      }
    }

    if (tags.wikipedia) {
      const parsed = parseWikiTagValue(tags.wikipedia);
      if (parsed) {
        for (const pack of this.packsFor('wikipedia', parsed.language ?? lang)) {
          const hit = await this.probeTitleInPack(pack, parsed.title);
          if (hit) {
            const article = extractReaderArticleFromHtml(hit.html, {
              articleUrl: hit.url,
              fallbackTitle: query.name || parsed.title,
              sourceKind: 'wikipedia',
              zimId: pack.id,
              resolutionMethod: 'explicit-tag',
              matchedPath: hit.matchedPath,
            });
            this.articleCache.set(cacheKey, article);
            return article;
          }
        }
      }
    }

    // Ignore generic category-only POI titles during automatic title/suggest fallback
    // (explicit `wikivoyage` / `wikipedia` tags above are still honored).
    if (isGenericPoiTitle(query.name)) {
      this.articleCache.set(cacheKey, null);
      return null;
    }

    // Priority (b): Direct same-origin probe `/content/<wikivoyage-id>/A/<Title>` -> fallback wikipedia
    const directCandidates = [query.name.trim()];
    if (query.regionHint && !query.name.includes(',')) {
      directCandidates.push(`${query.name.trim()}, ${query.regionHint.trim()}`);
    }

    for (const kind of ['wikivoyage', 'wikipedia'] as const) {
      for (const pack of this.packsFor(kind, lang)) {
        for (const titleCandidate of directCandidates) {
          if (!titleCandidate) continue;
          const hit = await this.probeTitleInPack(pack, titleCandidate);
          if (hit) {
            const article = extractReaderArticleFromHtml(hit.html, {
              articleUrl: hit.url,
              fallbackTitle: query.name || titleCandidate,
              sourceKind: kind,
              zimId: pack.id,
              resolutionMethod: 'direct-probe',
              matchedPath: hit.matchedPath,
            });
            this.articleCache.set(cacheKey, article);
            return article;
          }
        }
      }
    }

    // Priority (c): Same-origin Kiwix `/suggest?content=<id>&term=<query>` fuzzy lookup fallback
    for (const kind of ['wikivoyage', 'wikipedia'] as const) {
      for (const pack of this.packsFor(kind, lang)) {
        const hit = await this.suggestInPack(pack, query.name);
        if (hit) {
          const article = extractReaderArticleFromHtml(hit.html, {
            articleUrl: hit.url,
            fallbackTitle: query.name,
            sourceKind: kind,
            zimId: pack.id,
            resolutionMethod: 'kiwix-suggest',
            matchedPath: hit.matchedPath,
          });
          this.articleCache.set(cacheKey, article);
          return article;
        }
      }
    }

    this.articleCache.set(cacheKey, null);
    return null;
  }

  /**
   * Fetch an offline Wikivoyage itinerary article by title/query and parse it into
   * ordered Tour stops with coordinates.
   */
  public async fetchWikivoyageItinerary(titleOrQuery: string): Promise<ParsedWikivoyageItinerary | null> {
    if (!this.discovered) {
      await this.discover();
    }
    const wvPacks = this.packsFor('wikivoyage', this.preferredLanguage);
    if (wvPacks.length === 0) return null;

    for (const pack of wvPacks) {
      const hit =
        (await this.probeTitleInPack(pack, titleOrQuery)) ??
        (await this.suggestInPack(pack, titleOrQuery));
      if (hit) {
        return parseWikivoyageItinerary(hit.html, {
          articleUrl: hit.url,
        });
      }
    }
    return null;
  }

  /**
   * Load an internal same-origin article URL (e.g. from clicking a link inside Clean Reader View).
   */
  public async loadSameOriginArticleUrl(rawUrl: string): Promise<WikiGuideArticle | null> {
    const safeUrl = resolveSameOriginUrl(rawUrl, this.baseUrl);
    if (!safeUrl) return null;
    if (!this.discovered) {
      await this.discover();
    }
    const matchingPack = this.packs.find((p) => safeUrl.href.startsWith(p.contentBase));
    if (!matchingPack) return null;
    const relPath = safeUrl.href.slice(matchingPack.contentBase.length);
    const hit = await this.fetchHtmlIfOk(matchingPack, relPath);
    if (!hit) return null;
    return extractReaderArticleFromHtml(hit.html, {
      articleUrl: hit.url,
      fallbackTitle: decodeURIComponentSafe(relPath.replace(/^A\//, '').replace(/_/g, ' ')),
      sourceKind: matchingPack.kind,
      zimId: matchingPack.id,
      resolutionMethod: 'direct-probe',
      matchedPath: hit.matchedPath,
    });
  }
}
