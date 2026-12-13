# easternvikings.tech

Pure-HTML static website and Fogg changelog for **Eastern Vikings OÜ**, deployed automatically to GitHub Pages at `https://easternvikings.tech` and `https://easternvikings.tech/fogg/`.

## Edit the site visually (HTML UI Editor)

Launch the zero-dependency local editor:

```bash
python3 editor.py
```

Opens at `http://127.0.0.1:4174`:

- Edit any page (`/`, `/fogg/`, `/404.html`, custom pages, or Fogg changelog posts) directly in **Visual**, **Split**, or **HTML** source mode.
- Create new pure-HTML pages (`pages/<slug>.html`) or changelog posts (`content/fogg/posts/`).
- Saving writes clean semantic HTML (stripping accidental inline styles) and rebuilds `dist/` immediately.
- Click **Publish to prod…** to inspect `git diff`, commit, and push to `master`.

## Build & preview from CLI

```bash
python3 build.py
python3 -m http.server -d dist 4173
```

Pushing to `master` builds `dist/` via GitHub Actions and deploys to GitHub Pages automatically.
