// Local ambient declarations for Cloudflare Workers + WebCrypto under TS 5 (zero @cloudflare/workers-types).

interface D1ResultMeta {
  duration?: number;
  changes?: number;
  last_row_id?: number;
  changed_db?: boolean;
}

interface D1Result<T = Record<string, unknown>> {
  results: T[];
  success: boolean;
  meta: D1ResultMeta;
}

interface D1PreparedStatement {
  bind(...values: unknown[]): D1PreparedStatement;
  first<T = Record<string, unknown>>(colName?: string): Promise<T | null>;
  run<T = Record<string, unknown>>(): Promise<D1Result<T>>;
  all<T = Record<string, unknown>>(): Promise<D1Result<T>>;
}

interface D1Database {
  prepare(query: string): D1PreparedStatement;
  batch<T = Record<string, unknown>>(statements: D1PreparedStatement[]): Promise<D1Result<T>[]>;
  exec(query: string): Promise<{ count: number; duration: number }>;
}

interface R2Object {
  key: string;
  size: number;
  etag: string;
}

interface R2Bucket {
  get(key: string): Promise<{ text(): Promise<string>; arrayBuffer(): Promise<ArrayBuffer> } | null>;
  put(key: string, value: string | ArrayBuffer | ArrayBufferView): Promise<R2Object | null>;
}

interface Pipeline {
  send(records: Record<string, unknown>[]): Promise<void>;
}

interface ExecutionContext {
  waitUntil(promise: Promise<unknown>): void;
  passThroughOnException(): void;
}

interface IncomingRequestCfProperties {
  asn?: number | string;
  colo?: string;
}

interface HeadersInitRecord {
  [key: string]: string;
}

declare class Headers {
  constructor(init?: Headers | HeadersInitRecord | Array<[string, string]>);
  get(name: string): string | null;
  set(name: string, value: string): void;
  has(name: string): boolean;
}

interface RequestInit {
  method?: string;
  headers?: Headers | HeadersInitRecord | Array<[string, string]>;
  body?: string | ArrayBuffer | Uint8Array | null;
}

declare class Request {
  readonly url: string;
  readonly method: string;
  readonly headers: Headers;
  readonly cf?: IncomingRequestCfProperties;
  constructor(input: string | Request, init?: RequestInit);
  json<T = unknown>(): Promise<T>;
  text(): Promise<string>;
  arrayBuffer(): Promise<ArrayBuffer>;
}

interface ResponseInit {
  status?: number;
  statusText?: string;
  headers?: Headers | HeadersInitRecord | Array<[string, string]>;
}

declare class Response {
  readonly status: number;
  readonly ok: boolean;
  readonly headers: Headers;
  constructor(body?: string | ArrayBuffer | Uint8Array | null, init?: ResponseInit);
  json<T = unknown>(): Promise<T>;
  text(): Promise<string>;
}

declare class URL {
  readonly pathname: string;
  readonly searchParams: { get(name: string): string | null };
  constructor(url: string, base?: string);
}

declare class TextEncoder {
  encode(input?: string): Uint8Array;
}

declare class TextDecoder {
  decode(input?: ArrayBuffer | ArrayBufferView): string;
}

interface CryptoKey {
  readonly type: string;
  readonly extractable: boolean;
}

interface SubtleCrypto {
  digest(algorithm: string, data: ArrayBuffer | ArrayBufferView): Promise<ArrayBuffer>;
  importKey(
    format: "raw",
    keyData: ArrayBuffer | ArrayBufferView,
    algorithm: string | { name: string; hash?: string },
    extractable: boolean,
    keyUsages: string[],
  ): Promise<CryptoKey>;
  sign(
    algorithm: string | { name: string },
    key: CryptoKey,
    data: ArrayBuffer | ArrayBufferView,
  ): Promise<ArrayBuffer>;
  verify(
    algorithm: string | { name: string },
    key: CryptoKey,
    signature: ArrayBuffer | ArrayBufferView,
    data: ArrayBuffer | ArrayBufferView,
  ): Promise<boolean>;
}

declare const crypto: {
  readonly subtle: SubtleCrypto;
  getRandomValues<T extends ArrayBufferView>(array: T): T;
};

declare function atob(data: string): string;
declare function btoa(data: string): string;

interface Env {
  DB: D1Database;
  PARQUET_BUCKET?: R2Bucket;
  RECEIPT_PIPELINE?: Pipeline;
  DAILY_ASN_SALT: string;
  SPOT_CHECK_BEARER_TOKEN?: string;
  ENVIRONMENT?: string;
  MAX_RECEIPTS_PER_BATCH?: string;
  CLAIM_CHALLENGE_TTL_S?: string;
  [key: string]: unknown;
}

interface ExportedHandler<E = Env> {
  fetch(request: Request, env: E, ctx: ExecutionContext): Promise<Response>;
}
