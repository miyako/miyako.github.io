import { access, copyFile, mkdir, readFile } from 'node:fs/promises';
import path from 'node:path';

const sourceRoot = path.resolve(process.argv[2] ?? '');
if (!process.argv[2]) {
  throw new Error('Usage: node scripts/sync_ard_catalog.mjs <catalog-source-directory>');
}

const publicRoot = path.resolve(process.argv[3] ?? 'public');
const catalogPaths = [
  '.well-known/ai-catalog.json',
  '4d-skills/.well-known/ai-catalog.json',
];

let sourcePath;
for (const relativePath of catalogPaths) {
  const candidate = path.join(sourceRoot, relativePath);
  try {
    await access(candidate);
    sourcePath = candidate;
    break;
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
}

if (!sourcePath) {
  throw new Error(`No ARD catalog found under ${sourceRoot}`);
}

const catalog = JSON.parse(await readFile(sourcePath, 'utf8'));
if (!catalog || typeof catalog !== 'object' || !Array.isArray(catalog.entries)) {
  throw new Error(`Invalid ARD catalog structure in ${sourcePath}`);
}

const targetPath = path.join(publicRoot, '.well-known', 'ai-catalog.json');
try {
  await access(targetPath);
  throw new Error(
    `Refusing to overwrite ${targetPath}; integrate its contents before syncing the upstream catalog`,
  );
} catch (error) {
  if (error.code !== 'ENOENT') throw error;
}

await mkdir(path.dirname(targetPath), { recursive: true });
await copyFile(sourcePath, targetPath);
console.log(`Synced ${sourcePath} to ${targetPath}`);
