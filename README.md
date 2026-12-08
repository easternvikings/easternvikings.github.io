# easternvikings.tech

Static website and Fogg changelog for **Eastern Vikings OÜ**, deployed automatically to GitHub Pages at `https://easternvikings.tech` and `https://easternvikings.tech/fogg/`.

## Publish a new Fogg post

1. Add a Markdown file to `content/fogg/posts/YYYY-MM-DD-your-slug.md`:

```markdown
---
title: Your Post Title
date: 2026-12-09
tag: Feature
version: v1.0.3
summary: One-sentence summary shown on /fogg/ and in the Atom feed.
---

Post body in Markdown...
```

2. Preview locally:

```bash
python3 build.py
python3 -m http.server -d dist 4173
```

3. Commit and push to `master` — GitHub Actions builds `dist/` and deploys automatically (without touching `easternvikings/fogg`'s verified marketplace commit SHA).
