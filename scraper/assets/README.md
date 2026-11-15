The Qidian decoder compares rendered glyph shapes against Source Han Sans CN
Regular 1.004. The reference is bundled so downloading a chapter does not depend
on a third-party font service or OCR model downloads.

Source: https://github.com/adobe-fonts/source-han-sans/blob/1.004R/SubsetOTF/CN/SourceHanSansCN-Regular.otf

The original font was losslessly repackaged as WOFF2 using fontTools. It is
licensed under the SIL Open Font License in OFL-SourceHanSans.txt. The 1.004
release matches the older outlines used by Qidian substantially better than
the current Source Han Sans releases.

Matching preserves bearings, proportions and horizontal reflections. The
decoder rejects shapes below its similarity or ambiguity thresholds. Future
reader fonts may require updating the reference rather than relaxing those
checks.
