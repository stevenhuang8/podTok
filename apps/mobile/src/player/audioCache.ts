import {
  CachesDirectoryPath,
  downloadFile,
  exists,
  mkdir,
  moveFile,
  readDir,
  unlink,
} from '@dr.pogodin/react-native-fs';

export interface AudioCache {
  /** A local file:// URI if the file is cached, else the remote URL. */
  uriFor(url: string): Promise<string>;
  /** Download these (in order) if they aren't cached yet. Never throws. */
  prefetch(urls: string[]): Promise<void>;
  /** Delete every cached file (Settings → debug). */
  clear(): Promise<void>;
}

/** Stable short file name for a URL (FNV-1a), keeping the extension for the player. */
/* eslint-disable no-bitwise -- FNV-1a hash */
export function cacheFileName(url: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < url.length; i++) {
    h ^= url.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  const path = url.split(/[?#]/)[0];
  const ext = /\.[a-z0-9]{2,5}$/i.exec(path)?.[0] ?? '.audio';
  return `${h.toString(16).padStart(8, '0')}-${url.length}${ext}`;
}
/* eslint-enable no-bitwise */

/**
 * Segment and intro audio downloaded ahead of time to the caches directory, so the next
 * few items play without the network (tunnels, dead zones). Downloads go to a `.part`
 * file and are renamed when complete, so a half-written file is never played. The oldest
 * files are deleted beyond `maxFiles`; the OS may also clear the caches directory.
 */
export class FsAudioCache implements AudioCache {
  private readonly inflight = new Map<string, Promise<void>>();
  private ready: Promise<void> | null = null;

  constructor(
    private readonly dir = `${CachesDirectoryPath}/podtok-audio`,
    private readonly maxFiles = 40,
  ) {}

  async uriFor(url: string): Promise<string> {
    const file = this.fileFor(url);
    try {
      return (await exists(file)) ? `file://${file}` : url;
    } catch {
      return url;
    }
  }

  async prefetch(urls: string[]): Promise<void> {
    try {
      await this.ensureDir();
      for (const url of urls) {
        await this.download(url);
      }
      await this.prune(new Set(urls.map(u => this.fileFor(u))));
    } catch {
      // Prefetching is best effort: playback falls back to streaming.
    }
  }

  async clear(): Promise<void> {
    try {
      for (const f of await readDir(this.dir)) {
        await unlink(f.path).catch(() => undefined);
      }
    } catch {
      // No cache directory yet: nothing to clear.
    }
  }

  private fileFor(url: string): string {
    return `${this.dir}/${cacheFileName(url)}`;
  }

  private ensureDir(): Promise<void> {
    this.ready ??= mkdir(this.dir).catch(() => undefined);
    return this.ready;
  }

  private download(url: string): Promise<void> {
    const existing = this.inflight.get(url);
    if (existing) {
      return existing;
    }
    const file = this.fileFor(url);
    const job = (async () => {
      if (await exists(file)) {
        return;
      }
      const part = `${file}.part`;
      const { statusCode } = await downloadFile({ fromUrl: url, toFile: part })
        .promise;
      if (statusCode >= 200 && statusCode < 300) {
        await moveFile(part, file);
      } else {
        await unlink(part).catch(() => undefined);
      }
    })()
      .catch(() => undefined)
      .finally(() => this.inflight.delete(url));
    this.inflight.set(url, job);
    return job;
  }

  private async prune(keep: Set<string>): Promise<void> {
    const files = (await readDir(this.dir)).filter(
      f => !f.name.endsWith('.part'),
    );
    if (files.length <= this.maxFiles) {
      return;
    }
    const oldestFirst = files
      .filter(f => !keep.has(f.path))
      .sort((a, b) => (a.mtime?.getTime() ?? 0) - (b.mtime?.getTime() ?? 0));
    for (const f of oldestFirst.slice(0, files.length - this.maxFiles)) {
      await unlink(f.path).catch(() => undefined);
    }
  }
}
