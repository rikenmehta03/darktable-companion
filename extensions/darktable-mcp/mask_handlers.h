// Included in mcp_tools.c. Keep protocol handling out of the native image API.
JsonObject *dt_bridge_mask_tool(const char *name, JsonObject *args,
                                GByteArray *preview, char **err);

static JsonNode *_mask_tool(const char *name, JsonObject *args)
{
  g_autoptr(GByteArray) png = g_byte_array_new();
  g_autofree char *error = NULL;
  g_autoptr(JsonObject) body = dt_bridge_mask_tool(name, args, png, &error);
  if(!body || error) return _text_result(error ? error : "Mask operation failed", TRUE);
  g_autoptr(JsonNode) root = json_node_new(JSON_NODE_OBJECT);
  json_node_set_object(root, body);
  g_autofree char *text = json_to_string(root, FALSE);
  JsonNode *result = _text_result(text, FALSE);
  if(png->len)
  {
    g_autoptr(JsonNode) image = _image_result(png->data, png->len);
    JsonArray *blocks = json_object_get_array_member(json_node_get_object(image), "content");
    json_array_add_element(json_object_get_array_member(json_node_get_object(result), "content"),
                           json_array_dup_element(blocks, 0));
  }
  return result;
}

#define MASK_HANDLER(key) static JsonNode *_mask_##key(JsonObject *args) \
  { return _mask_tool(#key, args); }
MASK_HANDLER(ai_segment)
MASK_HANDLER(ai_refine_mask)
MASK_HANDLER(list_masks)
MASK_HANDLER(preview_mask)
MASK_HANDLER(rename_mask)
MASK_HANDLER(delete_mask)
MASK_HANDLER(apply_mask)
#define COMPANION_MASK_HANDLERS \
  { "ai_segment", _mask_ai_segment }, \
  { "ai_refine_mask", _mask_ai_refine_mask }, \
  { "list_masks", _mask_list_masks }, \
  { "preview_mask", _mask_preview_mask }, \
  { "rename_mask", _mask_rename_mask }, \
  { "delete_mask", _mask_delete_mask }, \
  { "apply_mask", _mask_apply_mask },
