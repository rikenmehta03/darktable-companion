# Using Darkroom Companion

## Browse the private photo library

Open the Darkroom Companion home page to see the latest saved preview of each original. The gallery groups multiple edits of the same source. Search by filename, title, export name or image number such as `#12`. Filter to photos with or without deliveries and use the grid buttons to change thumbnail size.

Click a photo to browse its starting versions and distinct rendered previews. Use the left and right arrow keys for adjacent originals and Escape to return to the grid. Open **Exports** for previous deliveries, including files with repeated names. Click a compatible file to view it or use its download icon to save the original delivery. Files without a reliable match are under **Other exports**.

To compare two previews, open the first one and click **Compare**. Choose the second preview from the same photo or change the original in the dropdown. In **Slider**, drag anywhere on the photo or focus the divider and use the arrow keys. Double-click to recenter. **Side by side** shows both complete frames. Click A or B to replace that preview, use the swap button to reverse them, or choose **Done** to return to your original selection. Comparing stored previews leaves darktable and your exports unchanged.

Reloading the library reads the private Site’s stored results. **Refresh from darktable** in the viewer requests a new preview for the selected catalog image using the workstation. It does not generate a full-size export or restore an earlier edit. The gallery covers the Companion catalog. The separate desktop library stays private.

## Edit from ChatGPT

In a new ChatGPT conversation, select **Darkroom Companion** from the `@` menu using the account that owns the private Site. Ask “Open this photo and show me darktable’s starting preview.” Attach a supported photo or ask for the private upload page and select a CR3, DNG, JPEG, or TIFF. An upload can be up to 128 MiB. The workstation creates the factory edit and returns a preview and an image ID. Existing published photos are also available in the Companion catalog.

For a Canon RAW in Drive, select both **Google Drive** and **Darkroom Companion**. Try “Find Studio.CR3 in my Google Drive, open it in Darkroom Companion, and show me the starting preview.” ChatGPT retrieves the original file through Drive and passes it to `upload_cr3`. If the workstation is still importing, ChatGPT can use the returned job ID to get the preview and editable image ID.

To save this workflow as a personal ChatGPT skill, download **Darkroom Workflow** from the private Companion site. In ChatGPT on the web, choose **Plugins → Add ZIP file** if available, then select the plugin in a new chat. The skill uses the existing Drive and Companion connections.

Ask “Read the current exposure, increase it by half a stop, and show me the result.” ChatGPT uses darktable previews to refine the image, then shows the finished edit and asks once whether you are happy with it. Further adjustments use the current catalog history. The originally published version key still opens its saved preview. Native tools also cover image statistics, module parameter encoding and decoding, styles, ratings, color labels, and batch exports.

Ask “Export the current edit as a full-resolution JPEG.” Companion returns a private download. The friendly export also offers 16-bit TIFF and an explicit option to include location if the source has coordinates. The native export tool exposes the formats available in the pinned build. Saved previews can be viewed while Ubuntu is offline. New renders need the workstation awake and online, with the desktop window closed if desired.

The workstation publishes its MCP tool list at startup. Companion passes through the 21 original darktable tools and seven additional mask tools, including their arguments, results and errors. Four Companion helpers handle file transfer and review — `upload_cr3`, `import_photo`, `preview_photo` and `export_photo`. If a call returns a pending job ID, use `preview_photo(job_id)` to collect the result. Submitting the edit again creates another operation. [Upstream MCP manual](https://docs.darktable.org/usermanual/development/en/special-topics/program-invocation/darktable-mcp/)

Try “Select the bridge, brighten it by half a stop, and leave the sky and water alone. Show me the result.” ChatGPT chooses points on the current preview. Darktable runs SAM 2.1 Small on Ubuntu. The agent can inspect and correct the pink overlay before showing the finished edit. Follow up with “Reduce the bridge adjustment to a quarter stop” to revise the same masked instance. A selection can drive multiple adjustments. Refining it updates all of them. Ask for the overlay if you want to see the exact selection.

For continuing edits, use the image ID from `list_images`. The native server sees the Companion catalog, read-only photo copies, staged styles and a separate output folder. For a native `export_images` delivery, pass each returned path unchanged as `export_path` to `preview_photo` to get the latest private download for that path. A batch can contain up to 16 files of up to 512 MiB each.

To add a version from the workstation, select its RAW and darktable XMP history explicitly. From the workstation directory, use the same private state directory as the installed worker.

```sh
.venv/bin/python -m dtlook.plugin_worker --state "$STATE_DIR" register \
  --key "$VERSION_KEY" --title "$TITLE" --photo "$PHOTO_LABEL" --raw "$RAW" --xmp "$XMP"
.venv/bin/python -m dtlook.plugin_worker --state "$STATE_DIR" --origin "$SITE_ORIGIN" publish --key "$VERSION_KEY"
```
