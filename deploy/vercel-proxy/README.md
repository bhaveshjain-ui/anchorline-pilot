# Public dashboard link (Vercel)

https://anchorline-pilot-two.vercel.app passes every dashboard request straight to the cloud server on Render
(`vercel.json` rewrites), so the public link always shows the live pages. Nothing is stored on Vercel and no
secrets are here.

Replaced the earlier Blob-storage mirror (`deploy/vercel/`) on 16 Dec 2026: Vercel's free Blob quota was used up by
uploading 17 pages every 2 minutes and the store was suspended.
