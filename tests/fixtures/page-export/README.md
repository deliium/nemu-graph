# Page-export test font

`NotoSubset-Regular.ttf` is a redistributable subset of **Noto Sans CJK JP**
(face 0), version 2.004, from the system package
`/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc`.

- Upstream: Noto Sans CJK, Adobe/Google.
- License: SIL Open Font License 1.1 (`/usr/share/doc/fonts-noto-cjk/LICENSE` or
  <https://scripts.sil.org/OFL>).
- Purpose: cover the checked-in dialogue and SFX fixture characters without
  shipping the full CJK collection.

Reproduce the subset with the `page-export` extra:

```sh
python -m fontTools.subset /usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc \
  --font-number=0 \
  --text='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 .,!?-—「」、。アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワン待った？ザアまた明日雨の日約束二人向かい合う右側コマページ' \
  --layout-features='*' \
  --output-file=tests/fixtures/page-export/NotoSubset-Regular.ttf
```

The subset is test-only. Production requests pin their own font bytes and
SHA-256 in the inputs document.
