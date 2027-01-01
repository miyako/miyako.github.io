# miyako projects

A small, searchable front page for my open source 4D projects: plugins, components, extensions and web apps.

Built with [Astro](https://astro.build). Code blocks are highlighted at build time by a custom 4D lexer for [Rouge](https://github.com/rouge-ruby/rouge).

## Requirements

- Node.js 20.19+, 22.12+ or 24+
- Ruby 2.7+ with the `rouge` gem

## Development

```sh
npm install
gem install rouge -v 4.7.0
npm run dev
```

If Ruby/Rouge is installed through a version manager, point the build at the right interpreter:

```sh
ROUGE_RUBY=/path/to/ruby npm run dev
```

## Build

```sh
npm run build
npm run preview
```

The static site is written to `dist/`. The build fails with an explanatory error if Ruby or Rouge cannot be found.

## Deployment

Pushes to `master` are built and deployed by `.github/workflows/deploy.yml`. The workflow checks out the current `4d-skills` sources from `miyako/skills`, runs the upstream deterministic catalog generator and validator, and syncs the generated file before building. It also refreshes the catalog daily; the sync accepts both the root and existing `4d-skills/.well-known/ai-catalog.json` paths during a source-path transition. Only `public/.well-known/ai-catalog.json` is added, preserving other public assets, and the build fails rather than overwriting a site-local catalog already present. In the repository settings, **Pages → Source** must be set to **GitHub Actions** once; no branch-based Pages build is used.

## Adding a project

Projects live in [`src/data/projects.ts`](src/data/projects.ts). Each entry uses a display name, repository or app URL, description, category (`Plugin`, `Component`, `Webapp`, `Extension`), tags, optional `language`, and `featured: true` for the cards that appear first.

### Signing gate

A `Plugin`, and any `Component` that ships a CLI or a native helper, is listed only once its latest release is signed **on both platforms**. Because listing implies this, the index carries no per-project signing marker.

| Platform | Requirement |
|---|---|
| macOS | `Developer ID Application` signature with the hardened runtime on the `.bundle` and every Mach-O inside it, plus a notarization receipt (stapled ticket or an `Accepted` receipt in the release assets) |
| Windows | Authenticode signature with a valid digest and an RFC 3161 timestamp on every PE file shipped for Windows (`.4DX`, `.dll`, `.exe`) |

Check an entry before adding it, or re-check the whole listing:

```sh
python3 scripts/verify_signing.py --repo 4d-plugin-4D-for-MySQL
python3 scripts/verify_signing.py --jobs 5 --json /tmp/gate.json
```

The script reads `src/data/projects.ts`, downloads each latest release, and runs `codesign`/`xcrun stapler` and `osslsigncode` on the real binaries; it exits non-zero when a listed repository fails. It needs macOS (for `codesign` and `ditto`), `osslsigncode`, and an authenticated `gh`.

The Windows half is delivered by the fleet rollout in `miyako/4d-windows-signing` (`docs/fleet-rollout.md`), which enrols each repository in the central signer so that a release fails closed rather than publishing an unsigned binary.

#### Reviewed exceptions

Two entries cannot satisfy the rule as written, and each carries a claim in [`signing-exemptions.json`](signing-exemptions.json) instead:

| Claim | Meaning | Current entry |
|---|---|---|
| `no-windows-payload` | The release ships no PE file at all, so there is nothing to sign for Windows | `uzu` (Apple-GPU only) |
| `polyglot-ape` | Every PE finding is a Cosmopolitan APE (`MZqFpD='`), whose certificate-table slot is occupied by APE data and cannot carry Authenticode | `llamafile` |

An exemption is a re-checked claim, not a skip: the gate fails when the release stops matching the shape the claim was granted for (a PE appearing under `no-windows-payload`, or a non-APE executable under `polyglot-ape`), and every exemption needs a reason of at least ten characters. Add a new one only after the same kind of inspection.

## Adding a note

Notes are Markdown files in `src/content/notes/`. Front matter:

```yaml
---
title: Simple SQLite Client
project: 4d-plugin-simple-sqlite-client
description: Run SQL statements against a SQLite database from 4D.
---
```

Set `note: <slug>` on the matching project entry to link the card to `/notes/<slug>/`. Fence 4D code with `4d`:

````markdown
```4d
status:=SQLite EXECUTE ($path; $sql; $values)
```
````

The lexer understands 4D keywords, commands, constants, system variables, strings, comments and numbers, including the French token set.

## How highlighting works

1. [`scripts/rouge_4d.rb`](scripts/rouge_4d.rb) defines the 4D lexer (`Rouge::Lexers::FourD`).
2. [`scripts/highlight.rb`](scripts/highlight.rb) receives batches of `{lang, code}` on stdin and returns Rouge HTML.
3. [`src/lib/rehype-rouge.mjs`](src/lib/rehype-rouge.mjs) runs during the Astro build, replaces Markdown code blocks, and caches results per page.

Unknown fence languages fall back to plain text.

## Layout

```
scripts/            Rouge lexer and highlighter CLI
src/components/     project card
src/content/notes/  Markdown notes collection
src/data/           curated project list
src/layouts/        shared page shell, theme toggle
src/lib/            rehype plugin for build-time highlighting
src/pages/          home, note pages, 404
src/styles/         design tokens, layout, Rouge theme
```
