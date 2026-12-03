#!/usr/bin/env node
/**
 * Copies prebuilt Astryx stylesheets and bundled theme fonts from node_modules
 * into frontend/css/astryx/ so FastAPI (/static/) and Capacitor (webDir: frontend)
 * serve them directly with zero external runtime build step.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const rootDir = path.resolve(__dirname, '..');

const outDir = path.join(rootDir, 'frontend', 'css', 'astryx');
const outFontsDir = path.join(outDir, 'fonts');

fs.mkdirSync(outDir, { recursive: true });
fs.mkdirSync(outFontsDir, { recursive: true });

const filesToCopy = [
  {
    src: path.join(rootDir, 'node_modules', '@astryxdesign', 'core', 'src', 'reset.css'),
    dest: path.join(outDir, 'reset.css'),
  },
  {
    src: path.join(rootDir, 'node_modules', '@astryxdesign', 'core', 'dist', 'astryx.css'),
    dest: path.join(outDir, 'astryx.css'),
  },
  {
    src: path.join(rootDir, 'node_modules', '@astryxdesign', 'theme-neutral', 'dist', 'theme.css'),
    dest: path.join(outDir, 'theme-neutral.css'),
  },
  {
    src: path.join(rootDir, 'node_modules', '@astryxdesign', 'theme-neutral', 'fonts.css'),
    dest: path.join(outDir, 'fonts.css'),
  },
];

for (const { src, dest } of filesToCopy) {
  if (!fs.existsSync(src)) {
    throw new Error(`Missing Astryx asset: ${src}. Run npm install first.`);
  }
  fs.copyFileSync(src, dest);
}

const srcFontsDir = path.join(rootDir, 'node_modules', '@astryxdesign', 'theme-neutral', 'fonts');
if (fs.existsSync(srcFontsDir)) {
  for (const entry of fs.readdirSync(srcFontsDir)) {
    const srcFont = path.join(srcFontsDir, entry);
    const destFont = path.join(outFontsDir, entry);
    if (fs.statSync(srcFont).isFile()) {
      fs.copyFileSync(srcFont, destFont);
    }
  }
}

console.log('✅ Synced Astryx CSS and fonts into frontend/css/astryx/');
