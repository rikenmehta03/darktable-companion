---
name: darkroom-companion
description: Open a Canon RAW from Drive or chat in Darkroom Companion, refine a darktable edit, show one preview for review, and export the approved result on request. Use for follow-up edits to an existing Companion image too.
---

# Open a RAW

- **Drive filename or link.** Use Google Drive to locate the requested original in the named folder, or use the supplied Drive file link. If multiple originals still match, ask which the user means. Call Drive's `fetch` on the selected file with `download_raw_file: true` and `include_base64: false`.
- **Chat attachment.** Use its file reference directly. A photo already open in Companion can be edited by its existing `imgid`.
- For Drive, call Companion's `upload_cr3(drive_file=file_uri)`. The `drive_file` field takes the object returned by Drive. For a chat attachment, use `upload_cr3(file=attachment)`. Supply one source per call. If the reference lacks the original filename, pass the known Drive name as `filename`. A name ending in `.CR3.bin` is supported. Keep temporary download links inside tool calls.
- If a job is pending, use `preview_photo(job_id)` to retrieve that same job. If it remains queued after a reasonable wait, report its status and retain the ID for resuming. When the user only asks to open or preview a photo, show the image directly.

# Review once per round of edits

1. Work on the same `imgid`. Check `get_history` for existing adjustments and `module_schema` as needed. Use `preview_photo(imgid)` to inspect the current photo when needed. A saved `version_key` shows the starting version.
2. Apply the requested changes with `render`. A stack updates darktable's editable history and returns a reduced preview. Inspect it yourself and refine as needed. Keep intermediate checks internal unless the user asks to see them.
3. Show the latest preview once the edit is ready. Ask just “Are you happy with this edit?” and wait. If the user requests changes, refine the same image and show the revised result for review. If they only say no, ask what to change.
4. Use `export_photo` or `export_images` for requested delivery of the approved edit. When an export was already requested, approval is enough to proceed. A direct request to export the preview just shown also approves it. Otherwise leave the approved edit in the catalog.
5. For `export_images`, pass each returned path unchanged as `export_path` to `preview_photo` to get its private download link. Reuse that link for the user. Do not export the same file again to get a link.

# Selective edits

- For a local adjustment, inspect the current image and `list_masks` first. Reuse an existing AI object when it covers the requested area. Otherwise use `ai_segment` on the same image with normalized points measured on the preview. Choose a point well inside the subject and use `exclude: true` where the selection spills over.
- Inspect the pink overlay before editing. Refine with `ai_refine_mask` if needed. Keep overlays and intermediate results internal unless the user asks to see them. Refining a linked mask changes every adjustment using it.
- Use `apply_mask` with the chosen mask ID and named darktable module settings. Omit `multi_priority` for a new local adjustment. For a revision, use the existing operation and `multi_priority` from `list_masks`. Use `enabled: false` to turn an adjustment off. Only delete unused masks on explicit request.
- Show the clean photo preview for review once the requested changes are complete. The normal review and export rules still apply.

# If a step is unavailable

A Drive search result, thumbnail or sharing URL still needs the original-file fetch. If the authorized download expires before import, fetch that same original once more. In a chat with older tools, an attachment-capable `upload_cr3(file)` or `import_photo(file, filename)` also works when the client can pass the retrieved original as an attachment. If Drive cannot supply the original or the chat lacks a compatible import tool, explain which step is unavailable. A fresh chat with the plugin selected can load the current tools. Open the manual file picker with `import_photo(manual_upload=true)` when the user chooses it.
