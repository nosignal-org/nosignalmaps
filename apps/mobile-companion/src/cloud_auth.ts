/**
 * Personal cloud authentication & scope validation helpers for BYO HTTP Range slicing.
 *
 * Security & compliance invariants:
 * - Google Drive MUST strictly use CASA-safe `drive.file` scope (+ Picker file selection).
 *   Restricted `drive.readonly` and full-drive scopes are explicitly rejected.
 * - Microsoft OneDrive uses `Files.Read.Selected` (or `Files.Read` fallback) via Microsoft Graph.
 * - S3 / R2 / B2 / MinIO / Wasabi credentials and OAuth tokens are never persisted to plain logs.
 */

export const GOOGLE_DRIVE_SAFE_SCOPE = 'https://www.googleapis.com/auth/drive.file';
export const GOOGLE_DRIVE_DISALLOWED_SCOPES = [
  'https://www.googleapis.com/auth/drive.readonly',
  'https://www.googleapis.com/auth/drive',
  'drive.readonly',
] as const;

export const ONEDRIVE_SAFE_SCOPE = 'Files.Read.Selected';
export const ONEDRIVE_ALLOWED_SCOPES = ['Files.Read.Selected', 'Files.Read'] as const;

export const FREE_GMAIL_QUOTA_GB = 15;

export interface S3CredentialInput {
  providerKind?: 's3' | 'r2' | 'b2' | 'minio' | 'wasabi' | 's3_compatible';
  presignedUrl?: string;
  idxPresignedUrl?: string;
  endpoint?: string;
  bucket?: string;
  objectKey?: string;
  idxObjectKey?: string;
  region?: string;
  accessKeyId?: string;
  secretAccessKey?: string;
  sessionToken?: string;
  pathStyle?: boolean;
}

export interface GoogleDriveCredentialInput {
  fileId: string;
  idxFileId?: string;
  apiBase?: string;
  accessToken: string;
  scope?: string;
  accountPlanGb?: number;
}

export interface OneDriveCredentialInput {
  itemId?: string;
  idxItemId?: string;
  shareId?: string;
  idxShareId?: string;
  graphBase?: string;
  accessToken: string;
  scope?: string;
}

export interface QuotaWarningResult {
  warn: boolean;
  code: 'quota_warning_15gb' | null;
  message: string | null;
}

export interface ScopeValidationResult {
  valid: boolean;
  code: 'ok' | 'insufficient_scope' | 'restricted_scope_disallowed';
  message: string;
  normalizedScope: string;
}

export interface GooglePickerSelection {
  fileId: string;
  idxFileId?: string;
  name: string;
  sizeBytes?: number;
  mimeType?: string;
}

export interface GooglePickerSessionConfig {
  appId: string;
  clientId: string;
  developerKey: string;
  scope: typeof GOOGLE_DRIVE_SAFE_SCOPE;
  mimeTypes: string[];
  queryHint: string;
}

/**
 * Validates that Google Drive OAuth scopes strictly use CASA-safe `drive.file`
 * and explicitly reject `drive.readonly` or full `drive` access.
 */
export function validateGoogleDriveScope(scopes: string | string[]): ScopeValidationResult {
  const list = Array.isArray(scopes)
    ? scopes
    : scopes
        .split(/[\s,]+/)
        .map((s) => s.trim())
        .filter(Boolean);
  const lower = list.map((s) => s.toLowerCase());

  if (
    lower.some(
      (s) =>
        s === 'drive.readonly' ||
        s === 'https://www.googleapis.com/auth/drive.readonly' ||
        s === 'https://www.googleapis.com/auth/drive' ||
        s === 'drive',
    )
  ) {
    return {
      valid: false,
      code: 'restricted_scope_disallowed',
      message:
        'Restricted Google Drive scope (drive.readonly / drive) is disallowed. Request only CASA-safe drive.file with Google Picker.',
      normalizedScope: '',
    };
  }

  const hasSafe = lower.some(
    (s) => s === 'drive.file' || s === GOOGLE_DRIVE_SAFE_SCOPE.toLowerCase(),
  );
  if (!hasSafe) {
    return {
      valid: false,
      code: 'insufficient_scope',
      message: `Google Drive requires ${GOOGLE_DRIVE_SAFE_SCOPE} scope.`,
      normalizedScope: '',
    };
  }

  return {
    valid: true,
    code: 'ok',
    message: 'CASA-safe drive.file scope verified.',
    normalizedScope: GOOGLE_DRIVE_SAFE_SCOPE,
  };
}

/**
 * Emits a pre-copy storage quota warning for 15 GB free Gmail accounts before
 * storing multi-GB `.zim` archives in personal Google Drive.
 */
export function evaluateGoogleStorageQuotaWarning(
  accountPlanGb?: number,
  estimatedArchiveBytes?: number,
): QuotaWarningResult {
  const isFree15 = accountPlanGb !== undefined && accountPlanGb <= FREE_GMAIL_QUOTA_GB;
  const largeArchive =
    estimatedArchiveBytes !== undefined && estimatedArchiveBytes >= 4 * 1024 * 1024 * 1024;
  if (isFree15 || (accountPlanGb === undefined && largeArchive)) {
    return {
      warn: true,
      code: 'quota_warning_15gb',
      message:
        'Free 15 GB Google Drive accounts have limited capacity for multi-GB regional .zim archives. Consider Google One (100 GB / 2 TB) or Backblaze B2 / Cloudflare R2 for large packs.',
    };
  }
  return { warn: false, code: null, message: null };
}

/**
 * Builds an OAuth 2.0 PKCE authorization URL strictly constrained to `drive.file`.
 */
export function buildGoogleDriveOAuthUrl(params: {
  clientId: string;
  redirectUri: string;
  state: string;
  codeChallenge: string;
}): string {
  const url = new URL('https://accounts.google.com/o/oauth2/v2/auth');
  url.searchParams.set('client_id', params.clientId.trim());
  url.searchParams.set('redirect_uri', params.redirectUri.trim());
  url.searchParams.set('response_type', 'code');
  url.searchParams.set('scope', GOOGLE_DRIVE_SAFE_SCOPE);
  url.searchParams.set('state', params.state);
  url.searchParams.set('code_challenge', params.codeChallenge);
  url.searchParams.set('code_challenge_method', 'S256');
  url.searchParams.set('include_granted_scopes', 'false');
  return url.toString();
}

/**
 * Builds a Google Picker configuration filtered for `.zim` and `.zim.idx` archives.
 */
export function createGooglePickerSessionConfig(params: {
  appId: string;
  clientId: string;
  developerKey: string;
}): GooglePickerSessionConfig {
  return {
    appId: params.appId.trim(),
    clientId: params.clientId.trim(),
    developerKey: params.developerKey.trim(),
    scope: GOOGLE_DRIVE_SAFE_SCOPE,
    mimeTypes: ['application/octet-stream', 'application/json', 'application/x-zim'],
    queryHint: '.zim',
  };
}

/**
 * Normalizes a Google Picker callback payload into `(fileId, idxFileId)` references.
 */
export function parseGooglePickerSelection(docs: Array<Record<string, unknown>>): GooglePickerSelection | null {
  if (!Array.isArray(docs) || docs.length === 0) return null;
  let zimDoc: Record<string, unknown> | undefined;
  let idxDoc: Record<string, unknown> | undefined;

  for (const d of docs) {
    const name = String(d.name ?? '').toLowerCase();
    if (name.endsWith('.zim.idx')) {
      idxDoc = d;
    } else if (name.endsWith('.zim') || !zimDoc) {
      zimDoc = d;
    }
  }
  if (!zimDoc) return null;
  const fileId = String(zimDoc.id ?? '').trim();
  if (!fileId) return null;
  const idxFileId = idxDoc ? String(idxDoc.id ?? '').trim() || undefined : undefined;
  const sizeRaw = Number(zimDoc.sizeBytes ?? zimDoc.size ?? NaN);
  return {
    fileId,
    idxFileId,
    name: String(zimDoc.name ?? 'remote.zim'),
    sizeBytes: Number.isFinite(sizeRaw) && sizeRaw > 0 ? sizeRaw : undefined,
    mimeType: zimDoc.mimeType ? String(zimDoc.mimeType) : undefined,
  };
}

/**
 * Validates Microsoft Graph OneDrive scopes (`Files.Read.Selected` preferred).
 */
export function validateOneDriveScope(scopes: string | string[]): ScopeValidationResult {
  const list = Array.isArray(scopes)
    ? scopes
    : scopes
        .split(/[\s,]+/)
        .map((s) => s.trim())
        .filter(Boolean);
  const lower = list.map((s) => s.toLowerCase());
  const matched = ONEDRIVE_ALLOWED_SCOPES.find((allowed) => lower.includes(allowed.toLowerCase()));
  if (!matched) {
    return {
      valid: false,
      code: 'insufficient_scope',
      message: `OneDrive requires ${ONEDRIVE_SAFE_SCOPE} (or Files.Read) scope.`,
      normalizedScope: '',
    };
  }
  return {
    valid: true,
    code: 'ok',
    message: `Microsoft Graph scope ${matched} verified.`,
    normalizedScope: matched,
  };
}

export function buildMicrosoftGraphOAuthUrl(params: {
  clientId: string;
  redirectUri: string;
  state: string;
  codeChallenge: string;
  tenant?: string;
  scope?: string;
}): string {
  const tenant = (params.tenant ?? 'consumers').trim();
  const scopeCheck = validateOneDriveScope(params.scope ?? ONEDRIVE_SAFE_SCOPE);
  if (!scopeCheck.valid) {
    throw new Error(scopeCheck.message);
  }
  const url = new URL(`https://login.microsoftonline.com/${tenant}/oauth2/v2.0/authorize`);
  url.searchParams.set('client_id', params.clientId.trim());
  url.searchParams.set('redirect_uri', params.redirectUri.trim());
  url.searchParams.set('response_type', 'code');
  url.searchParams.set('scope', `${scopeCheck.normalizedScope} offline_access`);
  url.searchParams.set('state', params.state);
  url.searchParams.set('code_challenge', params.codeChallenge);
  url.searchParams.set('code_challenge_method', 'S256');
  return url.toString();
}

function isLoopbackHost(hostname: string): boolean {
  const h = hostname.toLowerCase();
  return h === 'localhost' || h === '127.0.0.1' || h === '[::1]';
}

export interface CredentialValidationOutcome {
  valid: boolean;
  errors: string[];
  warnings: string[];
  redactedSummary: Record<string, string | boolean | undefined>;
}

/**
 * Validates S3 / Cloudflare R2 / Backblaze B2 / MinIO / Wasabi connection configuration.
 */
export function validateS3CompatibleConfig(cfg: S3CredentialInput): CredentialValidationOutcome {
  const errors: string[] = [];
  const warnings: string[] = [];

  if (cfg.presignedUrl?.trim()) {
    try {
      const u = new URL(cfg.presignedUrl.trim());
      if (u.protocol !== 'https:' && !(u.protocol === 'http:' && isLoopbackHost(u.hostname))) {
        errors.push('Presigned URL must use HTTPS for non-loopback hosts.');
      }
    } catch {
      errors.push('Invalid presignedUrl.');
    }
  } else {
    if (!cfg.endpoint?.trim()) {
      errors.push('Missing S3 endpoint URL (or provide presignedUrl).');
    } else {
      try {
        const u = new URL(cfg.endpoint.trim());
        if (u.protocol !== 'https:' && !(u.protocol === 'http:' && isLoopbackHost(u.hostname))) {
          errors.push('S3 endpoint must use HTTPS for non-loopback hosts.');
        }
      } catch {
        errors.push('Invalid S3 endpoint URL.');
      }
    }
    if (!cfg.bucket?.trim()) errors.push('Missing S3 bucket name.');
    if (!cfg.objectKey?.trim()) errors.push('Missing S3 objectKey.');
    if (!cfg.accessKeyId?.trim()) errors.push('Missing S3 accessKeyId.');
    if (!cfg.secretAccessKey?.trim()) errors.push('Missing S3 secretAccessKey.');
  }

  if (cfg.providerKind === 'r2' && cfg.region && cfg.region !== 'auto') {
    warnings.push('Cloudflare R2 normally uses region "auto".');
  }

  return {
    valid: errors.length === 0,
    errors,
    warnings,
    redactedSummary: {
      providerKind: cfg.providerKind ?? 's3_compatible',
      endpoint: cfg.endpoint,
      bucket: cfg.bucket,
      objectKey: cfg.objectKey,
      region: cfg.region ?? 'us-east-1',
      hasPresignedUrl: Boolean(cfg.presignedUrl?.trim()),
      hasAccessKey: Boolean(cfg.accessKeyId?.trim()),
      hasSecretKey: Boolean(cfg.secretAccessKey?.trim()),
    },
  };
}

export function validateGoogleDriveConfig(
  cfg: GoogleDriveCredentialInput,
): CredentialValidationOutcome {
  const errors: string[] = [];
  const warnings: string[] = [];
  const scopeRes = validateGoogleDriveScope(cfg.scope ?? GOOGLE_DRIVE_SAFE_SCOPE);
  if (!scopeRes.valid) {
    errors.push(scopeRes.message);
  }
  if (!cfg.fileId?.trim() || cfg.fileId.includes('/') || cfg.fileId.includes('..')) {
    errors.push('Invalid Google Drive fileId.');
  }
  if (!cfg.accessToken?.trim()) {
    errors.push('Missing Google Drive OAuth accessToken.');
  }
  const quota = evaluateGoogleStorageQuotaWarning(cfg.accountPlanGb);
  if (quota.warn && quota.message) {
    warnings.push(quota.message);
  }
  return {
    valid: errors.length === 0,
    errors,
    warnings,
    redactedSummary: {
      providerKind: 'google_drive',
      fileId: cfg.fileId,
      idxFileId: cfg.idxFileId,
      scope: scopeRes.normalizedScope || cfg.scope,
      hasAccessToken: Boolean(cfg.accessToken?.trim()),
    },
  };
}

export function validateOneDriveConfig(cfg: OneDriveCredentialInput): CredentialValidationOutcome {
  const errors: string[] = [];
  const warnings: string[] = [];
  const scopeRes = validateOneDriveScope(cfg.scope ?? ONEDRIVE_SAFE_SCOPE);
  if (!scopeRes.valid) {
    errors.push(scopeRes.message);
  }
  if (!cfg.itemId?.trim() && !cfg.shareId?.trim()) {
    errors.push('OneDrive requires itemId or shareId.');
  }
  if (!cfg.accessToken?.trim()) {
    errors.push('Missing Microsoft Graph accessToken.');
  }
  return {
    valid: errors.length === 0,
    errors,
    warnings,
    redactedSummary: {
      providerKind: 'one_drive',
      itemId: cfg.itemId,
      shareId: cfg.shareId,
      scope: scopeRes.normalizedScope || cfg.scope,
      hasAccessToken: Boolean(cfg.accessToken?.trim()),
    },
  };
}
