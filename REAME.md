That uses the default settings and takes the title from the source file. To set things yourself, copy pirate-ship.yaml, point sources at the new PDF and run uv run kit_template.py my-kit.yaml. uv installs the three dependencies it needs: reportlab, pypdf and PyYAML, all permissive licenses.

What you can change in the kit file:

Title, version and subtitle: leave a line out to keep what the source PDF says, set version: now to use the current time, or set version: "" to hide it.
Logo: wordmark (the default, in the colors from your admin console), image with a PNG file, or none. You can also pass --logo file.png on the command line.
QR code: url: keep keeps the original code, which links to kits.littellifts.com. Any URL makes a new code. I checked that a new code scans to the right address.
Adding pieces: add more PDFs, or only some of their pages, to sources. Page numbers ("page N of M") update automatically.
Footer notes and scale bars can be edited too.

The script expects cut-sheet PDFs laid out like this one. It keeps anything drawn between the header and the footer and redraws everything else. If your other file has a different layout, send it over and I'll adjust the script. Adding single pieces from SVG files would be the natural next step.