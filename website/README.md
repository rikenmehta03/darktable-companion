# Private Companion website

Run `make setup-website` and `make test-website` from the repository root to build and check the fixture. See the [installation guide](../docs/INSTALL.md) for deployment settings and [security notes](../docs/SECURITY.md) for hosting requirements.

## Photo library

To compare edits, open a photo and select a preview. Click **Compare** to use it as A and choose B from the same original or another photo in the dropdown. Drag the **Slider** across the picture, or focus it and use the arrow keys. Double-click to center the divider. **Side by side** shows both full frames. Use A or B to change one preview, the swap button to reverse them and **Done** to return to the viewer. The browser uses existing previews, preserves each aspect ratio and queues no processing jobs.

Open the private home page to browse the latest stored preview of each original. Search filenames, version titles, image numbers with a # prefix, or exported filenames. Filter by export availability. Click a photo for saved versions and past previews. Use the left and right arrow keys to move between photos and Escape to close the viewer. Open Exports to view a browser-compatible file or download any completed delivery. Refresh from darktable requests a new preview for the selected image number. The library reload button only reads existing results.
