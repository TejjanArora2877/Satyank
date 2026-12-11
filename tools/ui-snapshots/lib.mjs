import fs from 'node:fs/promises';

// Value of a --flag on the command line, or the fallback
export function arg(name, fallback) {
  const i = process.argv.indexOf(name);
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : fallback;
}

export function flag(name) {
  return process.argv.includes(name);
}

// PNG file names in a folder; an empty list when the folder doesn't exist
export async function listPngs(dir) {
  try {
    return (await fs.readdir(dir)).filter((f) => f.endsWith('.png')).sort();
  } catch (err) {
    if (err.code === 'ENOENT') return [];
    throw err;
  }
}

// "app-results.mobile.png" -> "App results (mobile)"
export function label(file) {
  const [name, size] = file.replace(/\.png$/, '').split('.');
  const words = name.replace(/^landing-\d+-/, 'landing-').replace(/-/g, ' ');
  return `${words[0].toUpperCase()}${words.slice(1)} (${size})`;
}
