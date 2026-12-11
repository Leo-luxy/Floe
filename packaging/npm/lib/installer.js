'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const https = require('https');
const http = require('http');
const { execFileSync } = require('child_process');

const GITHUB_REPO = 'Leo-luxy/Floe';
const DOMESTIC_MIRRORS = [
  'https://ghfast.top/',
  'https://ghproxy.net/',
  'https://mirror.ghproxy.com/',
];

function resolvePlatformAsset(version, overridePlat, overrideArch) {
  const plat = overridePlat || process.platform;
  const rawArch = overrideArch || process.arch;

  if (plat === 'darwin') {
    if (rawArch !== 'arm64' && rawArch !== 'x64') {
      throw new Error(`Unsupported macOS CPU architecture: ${plat}-${rawArch}`);
    }
    return {
      archiveName: `Floe-v${version}-macos-${rawArch}.tar.gz`,
      exeRelPath: path.join('Floe', 'floe'),
      isZip: false,
    };
  }
  if (plat === 'win32') {
    if (rawArch !== 'x64' && rawArch !== 'arm64') {
      throw new Error(`Unsupported Windows CPU architecture: ${plat}-${rawArch} (requires 64-bit Windows)`);
    }
    return {
      archiveName: `Floe-v${version}-windows-x64.zip`,
      exeRelPath: path.join('Floe', 'Floe.exe'),
      isZip: true,
    };
  }
  if (plat === 'linux') {
    if (rawArch !== 'x64') {
      throw new Error(`Unsupported Linux CPU architecture: ${plat}-${rawArch} (currently x64 only)`);
    }
    return {
      archiveName: `Floe-v${version}-linux-x64.tar.gz`,
      exeRelPath: path.join('Floe', 'floe'),
      isZip: false,
    };
  }
  throw new Error(`Unsupported OS platform: ${plat}-${rawArch}`);
}

function getCacheBaseDir() {
  const home = os.homedir();
  if (process.platform === 'darwin') {
    return path.join(home, 'Library', 'Caches', 'Floe');
  }
  if (process.platform === 'win32') {
    const localAppData = process.env.LOCALAPPDATA || path.join(home, 'AppData', 'Local');
    return path.join(localAppData, 'Floe', 'Cache');
  }
  const xdgCache = process.env.XDG_CACHE_HOME || path.join(home, '.cache');
  return path.join(xdgCache, 'floe');
}

function getCacheRoot(version) {
  return path.join(getCacheBaseDir(), `v${version}`);
}

function parseSemver(verStr) {
  const cleaned = String(verStr || '').trim().replace(/^[vV]/, '');
  const nums = (cleaned.match(/\d+/g) || []).slice(0, 3).map((n) => parseInt(n, 10));
  while (nums.length < 3) nums.push(0);
  return nums;
}

function compareSemver(a, b) {
  const pa = parseSemver(a);
  const pb = parseSemver(b);
  for (let i = 0; i < 3; i += 1) {
    if (pa[i] !== pb[i]) return pa[i] - pb[i];
  }
  return 0;
}

function resolveInAppUpdatedExecutable(pkgVersion, exeRelPath) {
  const activeMetaPath = path.join(getCacheBaseDir(), 'active_version.json');
  if (!fs.existsSync(activeMetaPath)) {
    return null;
  }
  try {
    const raw = JSON.parse(fs.readFileSync(activeMetaPath, 'utf-8'));
    const activeVer = String((raw && raw.version) || '').trim();
    if (!activeVer || compareSemver(activeVer, pkgVersion) <= 0) {
      return null;
    }
    const candidateByVer = path.join(getCacheRoot(activeVer), exeRelPath);
    if (fs.existsSync(candidateByVer)) {
      return candidateByVer;
    }
    const recordedExe = String((raw && raw.exe_path) || '').trim();
    if (recordedExe && fs.existsSync(recordedExe)) {
      return recordedExe;
    }
  } catch (_) {}
  return null;
}

function _buildMirrorUrl(prefix, rawUrl) {
  const clean = String(prefix || '').trim().replace(/\/?$/, '/');
  return `${clean}${rawUrl}`;
}

function fetchText(url, redirectsLeft = 6, timeoutMs = 12000) {
  return new Promise((resolve, reject) => {
    if (redirectsLeft <= 0) {
      return reject(new Error('Too many HTTP redirects'));
    }
    const client = url.startsWith('https:') ? https : http;
    let settled = false;
    const done = (err, val) => {
      if (settled) return;
      settled = true;
      if (err) reject(err);
      else resolve(val);
    };
    const req = client.get(url, { headers: { 'User-Agent': 'Floe-NPM-Installer/2.0' } }, (res) => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
        res.resume();
        const nextUrl = new URL(res.headers.location, url).toString();
        return fetchText(nextUrl, redirectsLeft - 1, timeoutMs).then((v) => done(null, v), done);
      }
      if (res.statusCode !== 200) {
        res.resume();
        return done(new Error(`HTTP ${res.statusCode} when fetching ${url}`));
      }
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('error', done);
      res.on('aborted', () => done(new Error(`HTTP response aborted for ${url}`)));
      res.on('end', () => done(null, Buffer.concat(chunks).toString('utf-8')));
    });
    req.setTimeout(timeoutMs, () => {
      req.destroy(new Error(`Request timeout (${timeoutMs}ms) for ${url}`));
    });
    req.on('error', done);
  });
}

function parseSha256Sums(text, archiveName) {
  const targetBase = path.basename(archiveName);
  for (const rawLine of String(text || '').split(/\r?\n/)) {
    const m = rawLine.match(/^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$/);
    if (!m) continue;
    const digest = m[1].toLowerCase();
    const fname = path.basename(m[2].trim());
    if (fname === targetBase || m[2].trim() === archiveName) {
      return digest;
    }
  }
  return '';
}

function computeFileSha256(filePath) {
  return new Promise((resolve, reject) => {
    const hasher = crypto.createHash('sha256');
    const stream = fs.createReadStream(filePath);
    stream.on('data', (chunk) => hasher.update(chunk));
    stream.on('error', reject);
    stream.on('end', () => resolve(hasher.digest('hex').toLowerCase()));
  });
}

async function resolveExpectedSha256(version, archiveName, mirrorPrefix = '') {
  const sumsRawUrl = `https://github.com/${GITHUB_REPO}/releases/download/v${version}/SHA256SUMS.txt`;
  try {
    const txt = await fetchText(sumsRawUrl, 6, 8000);
    const officialSha = parseSha256Sums(txt, archiveName);
    if (officialSha) return officialSha;
  } catch (_) {}

  const mirrorPool = [];
  const cleanCustom = String(mirrorPrefix || '').trim();
  if (cleanCustom) mirrorPool.push(cleanCustom);
  for (const m of DOMESTIC_MIRRORS) {
    if (!mirrorPool.includes(m)) mirrorPool.push(m);
  }

  const counts = {};
  for (const prefix of mirrorPool) {
    try {
      const txt = await fetchText(_buildMirrorUrl(prefix, sumsRawUrl), 6, 8000);
      const digest = parseSha256Sums(txt, archiveName);
      if (digest) {
        counts[digest] = (counts[digest] || 0) + 1;
        if (counts[digest] >= 2) {
          return digest;
        }
      }
    } catch (_) {}
  }
  throw new Error(`Unable to obtain trusted SHA256 checksum for ${archiveName}`);
}

function downloadFile(url, destPath, redirectsLeft = 6) {
  return new Promise((resolve, reject) => {
    if (redirectsLeft <= 0) {
      return reject(new Error('Too many HTTP redirects'));
    }
    const client = url.startsWith('https:') ? https : http;
    let settled = false;
    const done = (err) => {
      if (settled) return;
      settled = true;
      if (err) {
        try {
          if (fs.existsSync(destPath)) fs.unlinkSync(destPath);
        } catch (_) {}
        reject(err);
      } else {
        resolve();
      }
    };

    const req = client.get(url, { headers: { 'User-Agent': 'Floe-NPM-Installer/2.0' } }, (res) => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
        res.resume();
        const nextUrl = new URL(res.headers.location, url).toString();
        return downloadFile(nextUrl, destPath, redirectsLeft - 1).then(() => done(null), done);
      }
      if (res.statusCode !== 200) {
        res.resume();
        return done(new Error(`HTTP ${res.statusCode} when fetching ${url}`));
      }
      const total = parseInt(res.headers['content-length'] || '0', 10);
      let downloaded = 0;
      let lastPct = -1;
      const out = fs.createWriteStream(destPath);
      res.on('data', (chunk) => {
        downloaded += chunk.length;
        if (total > 0) {
          const pct = Math.floor((downloaded / total) * 100);
          if (pct >= lastPct + 10) {
            lastPct = pct;
            process.stdout.write(`\r[Floe] Downloading runtime package... ${pct}%`);
          }
        }
      });
      res.on('error', (err) => {
        out.destroy();
        done(err);
      });
      res.on('aborted', () => {
        out.destroy();
        done(new Error(`Download aborted prematurely for ${url}`));
      });
      res.pipe(out);
      out.on('finish', () => {
        out.close(() => {
          if (total > 0) process.stdout.write('\n');
          if (total > 0 && downloaded !== total) {
            return done(new Error(`Incomplete download: expected ${total} bytes, got ${downloaded}`));
          }
          done(null);
        });
      });
      out.on('error', done);
    });
    req.setTimeout(30000, () => {
      req.destroy(new Error(`Download timed out after 30000ms: ${url}`));
    });
    req.on('error', done);
  });
}

async function ensureBinaryInstalled(version) {
  const spec = resolvePlatformAsset(version);
  const upgradedExe = resolveInAppUpdatedExecutable(version, spec.exeRelPath);
  if (upgradedExe) {
    return upgradedExe;
  }

  const baseDir = getCacheBaseDir();
  const cacheDir = getCacheRoot(version);
  const exePath = path.join(cacheDir, spec.exeRelPath);

  if (fs.existsSync(exePath)) {
    return exePath;
  }

  fs.mkdirSync(baseDir, { recursive: true });
  const rawUrl = `https://github.com/${GITHUB_REPO}/releases/download/v${version}/${spec.archiveName}`;
  const mirrorPrefix = (process.env.FLOE_GITHUB_MIRROR || '').trim();
  const downloadUrl = mirrorPrefix ? _buildMirrorUrl(mirrorPrefix, rawUrl) : rawUrl;

  const partArchive = path.join(baseDir, `${spec.archiveName}.${process.pid}.part`);
  const tmpExtractDir = path.join(baseDir, `.extract-v${version}-${process.pid}`);
  console.log(`[Floe] First-run setup: fetching ${spec.archiveName}...`);

  try {
    const expectedSha = await resolveExpectedSha256(version, spec.archiveName, mirrorPrefix);
    await downloadFile(downloadUrl, partArchive);
    const actualSha = await computeFileSha256(partArchive);
    if (actualSha !== expectedSha) {
      throw new Error(`SHA256 verification failed for ${spec.archiveName} (expected ${expectedSha}, got ${actualSha})`);
    }

    fs.rmSync(tmpExtractDir, { recursive: true, force: true });
    fs.mkdirSync(tmpExtractDir, { recursive: true });

    console.log('[Floe] Extracting runtime bundle...');
    if (spec.isZip) {
      execFileSync('powershell', [
        '-NoProfile',
        '-Command',
        'Expand-Archive -LiteralPath $env:FLOE_ZIP_SRC -DestinationPath $env:FLOE_ZIP_DST -Force',
      ], {
        stdio: 'inherit',
        env: Object.assign({}, process.env, {
          FLOE_ZIP_SRC: partArchive,
          FLOE_ZIP_DST: tmpExtractDir,
        }),
      });
    } else {
      execFileSync('tar', ['-xzf', partArchive, '-C', tmpExtractDir], { stdio: 'inherit' });
    }

    const tmpExePath = path.join(tmpExtractDir, spec.exeRelPath);
    if (!fs.existsSync(tmpExePath)) {
      throw new Error(`Extracted archive did not contain expected binary: ${tmpExePath}`);
    }
    if (!spec.isZip) {
      fs.chmodSync(tmpExePath, 0o755);
    }

    fs.rmSync(cacheDir, { recursive: true, force: true });
    fs.renameSync(tmpExtractDir, cacheDir);
  } catch (err) {
    try {
      fs.rmSync(tmpExtractDir, { recursive: true, force: true });
    } catch (_) {}
    throw err;
  } finally {
    try {
      if (fs.existsSync(partArchive)) fs.unlinkSync(partArchive);
    } catch (_) {}
  }

  if (!fs.existsSync(exePath)) {
    throw new Error(`Extracted archive did not contain expected binary: ${exePath}`);
  }
  return exePath;
}

module.exports = {
  ensureBinaryInstalled,
  resolvePlatformAsset,
  getCacheBaseDir,
  getCacheRoot,
  resolveInAppUpdatedExecutable,
  compareSemver,
};
