# Internet Archive (`archive_org`)

- **License URL:** https://archive.org/about/terms.php
- **License Read On:** 2026-12-06
- **Mode / Cost:** `api` / `free`

## Permitted Use Summary
Internet Archive is a non-profit library hosting user-submitted media under varying rights tags. In this pipeline, only items tagged Public Domain Mark, CC0, or CC-BY (with attribution) are accepted, and all accepted files are flagged `risk=archive_unverified`.

## Restrictions & Verify Per Client
- **verify per client:** Internet Archive provides "universal access to all knowledge" for research and does not verify or indemnify uploader copyright claims.
- **verify per client:** Missing model releases and property releases on archival people, buildings, and trademarks.
- **Rejected:** CC-NC, CC-ND, CC-SA, all-rights-reserved, missing rights metadata, TV/movie/news/sports/music-video clips, or visible brand logos.
- **Resolution rule:** Clips with height `< 1080` may only be used as `overlay_texture` (`<= 40%` opacity) or `pip` (`<= 50%` width), never fullscreen.
