// Compiled into dt_bridge.c at the pinned darktable revision. No private
// catalog SQL or binary history construction. Use the same forms and pixel
// sidecars as darktable's interactive AI object tool.
#include "common/ai/segmentation.h"
#include "common/densecrf.h"
#include "common/dtdata.h"
#include "common/mipmap_cache.h"
#include "develop/blend.h"
#include "develop/masks.h"
#include "develop/pixelpipe_hb.h"
#include "render_layout.h"

#define MODEL_ID "mask-object-sam21-small"
#define MAX_POINTS 64

// Catch mismatched build options before passing any structures to libdarktable.
_Static_assert(sizeof(dt_develop_t) == 3136 && sizeof(dt_image_t) == 2016
               && sizeof(dt_iop_module_t) == 1200 && sizeof(darktable) == 3760
               && offsetof(dt_iop_module_t, params) == 712
               && offsetof(dt_develop_t, forms) == 2280
               && sizeof(dt_masks_form_t) == 176 && sizeof(dt_masks_point_object_t) == 148
               && sizeof(dt_develop_blend_params_t) == 420, "incompatible darktable build");

static int _mask_int(JsonObject *args, const char *key, int fallback)
{
  JsonNode *n = json_object_get_member(args, key);
  if(!n) return fallback;
  if(json_node_get_value_type(n) != G_TYPE_INT64) return -1;
  gint64 value = json_node_get_int(n);
  return value >= 0 && value <= INT_MAX ? (int)value : -1;
}

static double _mask_number(JsonObject *o, const char *key)
{
  JsonNode *n = json_object_get_member(o, key);
  if(n && (json_node_get_value_type(n) == G_TYPE_DOUBLE
           || json_node_get_value_type(n) == G_TYPE_INT64))
    return json_node_get_double(n);
  return NAN;
}

static const char *_mask_string(JsonObject *o, const char *key)
{
  JsonNode *n = json_object_get_member(o, key);
  return n && json_node_get_value_type(n) == G_TYPE_STRING ? json_node_get_string(n) : NULL;
}

static gboolean _mask_name_valid(const char *name)
{
  if(!name || !*name || strlen(name) > 96 || !g_utf8_validate(name, -1, NULL))
    return FALSE;
  for(const char *p = name; *p; p = g_utf8_next_char(p))
    if(g_unichar_iscntrl(g_utf8_get_char(p))) return FALSE;
  return TRUE;
}

static gboolean _mask_linked(dt_develop_t *dev, dt_masks_form_t *form)
{
  for(GList *l = dev->forms; l; l = l->next)
  {
    dt_masks_form_t *group = l->data;
    if(!(group->type & DT_MASKS_GROUP)) continue;
    for(GList *p = group->points; p; p = p->next)
      if(((dt_masks_point_group_t *)p->data)->formid == form->formid) return TRUE;
  }
  return FALSE;
}

static void _mask_list(dt_develop_t *dev, JsonObject *out)
{
  JsonArray *array = json_array_new();
  json_object_set_array_member(out, "masks", array);
  for(GList *l = dev->forms; l; l = l->next)
  {
    dt_masks_form_t *f = l->data;
    if(!(f->type & DT_MASKS_OBJECT)) continue;
    JsonObject *item = json_object_new();
    json_array_add_object_element(array, item);
    json_object_set_int_member(item, "mask_id", f->formid);
    json_object_set_string_member(item, "name", f->name);
    const dt_dtdata_ref_t *ref = dt_masks_pixel_ref(f);
    json_object_set_boolean_member(item, "readable",
        ref && dt_masks_pixel_readable(dev->image_storage.id, ref, NULL));
    json_object_set_int_member(item, "point_count", MAX(0, (int)g_list_length(f->points)-1));
    JsonArray *uses = json_array_new();
    json_object_set_array_member(item, "modules", uses);
    for(GList *m = dev->iop; m; m = m->next)
    {
      dt_iop_module_t *mod = m->data;
      if(!mod->blend_params || !dt_masks_is_in_module(f->formid, mod)) continue;
      JsonObject *use = json_object_new();
      json_array_add_object_element(uses, use);
      json_object_set_string_member(use, "operation", mod->op);
      json_object_set_int_member(use, "multi_priority", mod->multi_priority);
      json_object_set_boolean_member(use, "enabled", mod->enabled);
      json_object_set_double_member(use, "opacity", mod->blend_params->opacity);
      dt_masks_form_t *grp = dt_masks_get_from_id(dev,
          dt_develop_blend_mask_group_id(mod, mod->blend_params));
      for(GList *p = grp ? grp->points : NULL; p; p = p->next)
      {
        dt_masks_point_group_t *member = p->data;
        if(member->formid == f->formid)
          json_object_set_boolean_member(use, "invert", (member->state & DT_MASKS_STATE_INVERSE) != 0);
      }
    }
  }
}

// Preview overlays are display only. The stored object is darktable's original
// floating-point selection, mapped through the export pipe, never this tint.
static gboolean _mask_overlay(const uint8_t *rgb, const float *mask, int w, int h,
                              GByteArray *png, JsonObject *out)
{
  cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_RGB24, w, h);
  if(cairo_surface_status(s) != CAIRO_STATUS_SUCCESS)
  {
    cairo_surface_destroy(s);
    return FALSE;
  }
  int selected = 0;
  for(int y = 0; y < h; y++)
  {
    uint32_t *row = (uint32_t *)(cairo_image_surface_get_data(s) + y*cairo_image_surface_get_stride(s));
    for(int x = 0; x < w; x++)
    {
      int i = y*w+x;
      const float a = 0.58f * CLAMP(mask[i], 0.f, 1.f);
      if(mask[i] > 0.5f) selected++;
      const uint8_t *p = rgb + 3*i;
      row[x] = ((uint32_t)(p[0]*(1-a)+255*a) << 16)
               | ((uint32_t)(p[1]*(1-a)+40*a) << 8) | (uint32_t)(p[2]*(1-a)+110*a);
    }
  }
  json_object_set_double_member(out, "selected_fraction", (double)selected / (w*h));
  cairo_surface_mark_dirty(s);
  const gboolean ok = cairo_surface_write_to_png_stream(s, _png_writer, png) == CAIRO_STATUS_SUCCESS;
  cairo_surface_destroy(s);
  return ok;
}

static float *_mask_read(dt_develop_t *dev, dt_masks_form_t *form,
                         const dt_masks_pixel_grid_t *grid)
{
  const dt_dtdata_ref_t *ref = dt_masks_pixel_ref(form);
  if(!ref) return NULL;
  dt_masks_pixel_cache_t *stored = dt_masks_pixel_get(dev->image_storage.id, ref, NULL);
  if(!stored) return NULL;
  float *mask = g_new(float, grid->rw * grid->rh);
  if(!dt_masks_pixel_to_render(stored, grid, grid->rw, grid->rh, mask))
    g_clear_pointer(&mask, g_free);
  dt_masks_pixel_release(stored);
  return mask;
}

_Static_assert(sizeof(dt_masks_pixel_render_t) == 8176 && sizeof(dt_dev_pixelpipe_t) == 4992,
               "incompatible pixel geometry");

// Map click positions through the same render geometry as the mask. The
// stored prompts are in input coordinates even on rotated and cropped photos.
static int _mask_prompts(dt_masks_pixel_render_t *r, dt_masks_form_t *form,
                         JsonObject *args, const dt_masks_pixel_grid_t *grid,
                         dt_seg_point_t *points, GList **prompts, char **err)
{
  JsonNode *node = json_object_get_member(args, "points");
  JsonArray *a = node && JSON_NODE_HOLDS_ARRAY(node) ? json_node_get_array(node) : NULL;
  const int n = a ? (int)json_array_get_length(a) : 0;
  GList *old = form->points ? form->points->next : NULL;
  if(n < 1 || n > MAX_POINTS || n + g_list_length(old) > MAX_POINTS)
  {
    _seterr(err, "Use 1 to 64 total include and exclude points per mask.");
    return 0;
  }

  int count = 0;
  gboolean positive = FALSE;
  float xy[2] __attribute__((aligned(64)));
  for(GList *l = old; l; l = l->next)
  {
    const dt_masks_point_object_t *p = l->data;
    xy[0] = p->prompt.pos[0] * r->pipe.iwidth;
    xy[1] = p->prompt.pos[1] * r->pipe.iheight;
    if(!dt_dev_distort_transform_plus(&r->dev, &r->pipe, 0, DT_DEV_TRANSFORM_DIR_ALL, xy, 1))
      goto geometry_error;
    xy[0] *= grid->scale;
    xy[1] *= grid->scale;
    if(xy[0]>=0 && xy[0]<grid->rw && xy[1]>=0 && xy[1]<grid->rh)
    {
      points[count++] = (dt_seg_point_t){xy[0], xy[1], (int)p->prompt.label};
      positive |= p->prompt.label == 1;
    }
    *prompts = g_list_append(*prompts, g_memdup2(p, sizeof(*p)));
  }
  for(int i = 0; i < n; i++)
  {
    JsonNode *item = json_array_get_element(a, i);
    JsonObject *pt = JSON_NODE_HOLDS_OBJECT(item) ? json_node_get_object(item) : NULL;
    const double x = pt ? _mask_number(pt, "x") : NAN;
    const double y = pt ? _mask_number(pt, "y") : NAN;
    JsonNode *exclude = pt ? json_object_get_member(pt, "exclude") : NULL;
    if(!(x >= 0 && x <= 1 && y >= 0 && y <= 1)
       || (exclude && json_node_get_value_type(exclude) != G_TYPE_BOOLEAN))
    {
      _seterr(err, "Each point needs normalized x and y from 0 to 1, and optional boolean exclude.");
      return 0;
    }
    const int include = !(exclude && json_node_get_boolean(exclude));
    positive |= include;
    xy[0] = x * (grid->rw - 1);
    xy[1] = y * (grid->rh - 1);
    points[count++] = (dt_seg_point_t){xy[0], xy[1], include};
    xy[0] /= grid->scale;
    xy[1] /= grid->scale;
    if(!dt_dev_distort_backtransform_plus(&r->dev, &r->pipe, 0, DT_DEV_TRANSFORM_DIR_ALL, xy, 1)
       || !isfinite(xy[0]) || !isfinite(xy[1])) goto geometry_error;
    dt_masks_point_object_t *prompt = g_new0(dt_masks_point_object_t, 1);
    prompt->prompt.pos[0] = xy[0] / r->pipe.iwidth;
    prompt->prompt.pos[1] = xy[1] / r->pipe.iheight;
    prompt->prompt.label = include;
    *prompts = g_list_append(*prompts, prompt);
  }
  if(positive) return count;
  _seterr(err, "Add at least one include point inside the visible subject.");
  return 0;
geometry_error:
  _seterr(err, "Could not map the points through the current crop and orientation.");
  return 0;
}

static gboolean _mask_select(dt_develop_t *dev, dt_masks_form_t *form, JsonObject *args,
                             gboolean preview_only, JsonObject *out, GByteArray *preview, char **err)
{
  dt_masks_pixel_grid_t grid = { .history_end = dev->history_end };
  dt_masks_pixel_render_t *r = dt_masks_pixel_render_init(dev->image_storage.id,
                            grid.history_end, &grid.width, &grid.height);
  dt_ai_environment_t *env = NULL;
  dt_seg_context_t *seg = NULL;
  GList *prompts = NULL;
  dt_seg_point_t points[MAX_POINTS];
  int count = 0, mw = 0, mh = 0;
  gboolean ok = FALSE;
  g_autofree uint8_t *rgb = NULL;
  g_autofree float *mask = NULL;
  if(!r || grid.width < 2 || grid.height < 2)
  {
    _seterr(err, "Cannot render the selected photo.");
    goto done;
  }
  grid.scale = fminf(1.f, 1024.f / MAX(grid.width, grid.height));
  grid.rw = MAX(1, (int)(grid.width * grid.scale));
  grid.rh = MAX(1, (int)(grid.height * grid.scale));
  if(!preview_only)
  {
    count = _mask_prompts(r, form, args, &grid, points, &prompts, err);
    if(!count) goto done;
  }
  rgb = dt_masks_pixel_render(r, grid.rw, grid.rh, grid.scale);
  dt_masks_pixel_render_cleanup(r);
  r = NULL;
  if(!rgb)
  {
    _seterr(err, "No RGB image for the selection.");
    goto done;
  }
  if(form->points)
  {
    mask = _mask_read(dev, form, &grid);
    if(!mask)
    {
      _seterr(err, "The saved mask is unavailable. Its .dtdata file must accompany the edit.");
      goto done;
    }
  }
  if(!preview_only)
  {
    env = dt_ai_env_init(NULL);
    seg = env ? dt_seg_load(env, MODEL_ID) : NULL;
    if(!seg || !dt_seg_encode_image(seg, rgb, grid.rw, grid.rh))
    {
      _seterr(err, "Darktable could not load or encode with SAM 2.1 Small. Check the local model and ONNX runtime.");
      goto done;
    }
    if(mask)
    {
      dt_seg_set_prev_mask(seg, mask, grid.rw, grid.rh);
      g_clear_pointer(&mask, g_free);
    }
    mask = dt_seg_compute_mask(seg, points, count, &mw, &mh);
    if(!mask || mw != grid.rw || mh != grid.rh)
    {
      _seterr(err, "Darktable could not decode this selection.");
      goto done;
    }
    dt_dense_crf_binary(mask, rgb, mw, mh, 5.f, 10.f, 3.f, 10.f, 3);
    gboolean found = FALSE;
    for(int i=0; i<mw*mh; i++)
      if(mask[i] > 0.5f) { found = TRUE; break; }
    if(!found)
    {
      _seterr(err, "No selection found. Try an include point inside the subject.");
      goto done;
    }
    // Never rely on the GUI preview pipe for input dimensions in headless mode.
    const int iw = dev->image_storage.width, ih = dev->image_storage.height;
    const double density = MIN(grid.scale, (double)DT_MASKS_PIXEL_MAX_STORED / MAX(iw,ih));
    const int tw = MAX(1, (int)ceil(iw * density)), th = MAX(1, (int)ceil(ih * density));
    dt_masks_point_object_t *head = g_new0(dt_masks_point_object_t, 1);
    dt_develop_t *saved = darktable.develop;
    darktable.develop = dev;
    const gboolean stored = dt_masks_pixel_store(mask, mw, mh, &grid, tw, th,
          form->points ? dt_masks_pixel_ref(form) : NULL, MODEL_ID " 1.0", &head->ref);
    darktable.develop = saved;
    if(!stored)
    {
      g_free(head);
      _seterr(err, "Darktable could not store the mask in the photo's .dtdata sidecar.");
      goto done;
    }
    g_list_free_full(form->points, g_free);
    form->points = g_list_prepend(prompts, head);
    prompts = NULL;
    json_object_set_string_member(out, "model", MODEL_ID);
  }
  ok = mask && _mask_overlay(rgb, mask, grid.rw, grid.rh, preview, out);
  if(!ok) _seterr(err, "Unable to preview the mask.");
done:
  if(r) dt_masks_pixel_render_cleanup(r);
  if(seg) dt_seg_free(seg);
  if(env) dt_ai_env_destroy(env);
  g_list_free_full(prompts, g_free);
  return ok;
}

static gboolean _mask_apply(dt_develop_t *dev, dt_masks_form_t *form, JsonObject *args,
                            JsonObject *out, char **err)
{
  const char *op = _mask_string(args, "operation");
  const int priority = _mask_int(args, "multi_priority", 0);
  JsonNode *params = json_object_get_member(args, "params");
  JsonNode *invert = json_object_get_member(args, "invert");
  JsonNode *enabled = json_object_get_member(args, "enabled");
  const gboolean has_opacity = json_object_has_member(args, "opacity");
  const double opacity = has_opacity ? _mask_number(args, "opacity") : 100;
  if(!op || !*op || priority < 0 || (priority == 0 && json_object_has_member(args, "multi_priority"))
     || !params || !JSON_NODE_HOLDS_OBJECT(params) || !(opacity >= 0 && opacity <= 100)
     || (invert && json_node_get_value_type(invert) != G_TYPE_BOOLEAN)
     || (enabled && json_node_get_value_type(enabled) != G_TYPE_BOOLEAN))
  {
    _seterr(err, "Supply an operation, named params, optional opacity 0–100, invert, enabled and a positive existing multi_priority.");
    return FALSE;
  }

  dt_iop_module_t *mod = dt_iop_get_module_by_op_priority(dev->iop, op, priority);
  if(!mod || !mod->so->have_introspection || !(mod->flags() & IOP_FLAGS_SUPPORTS_BLENDING)
     || (mod->flags() & (IOP_FLAGS_ONE_INSTANCE | IOP_FLAGS_NO_MASKS | IOP_FLAGS_NO_HISTORY_STACK))
     || mod->params_size != (int)mod->so->get_introspection()->size)
  {
    _seterr(err, "This module instance cannot accept a separate masked adjustment.");
    return FALSE;
  }
  const dt_dtdata_ref_t *ref = dt_masks_pixel_ref(form);
  if(!ref || !dt_masks_pixel_readable(dev->image_storage.id, ref, NULL))
  {
    _seterr(err, "The selected mask's pixels are missing.");
    return FALSE;
  }
  dt_masks_point_group_t *member = NULL;
  if(priority)
  {
    dt_masks_form_t *group = dt_masks_get_from_id(dev,
        dt_develop_blend_mask_group_id(mod, mod->blend_params));
    if(group && (group->type & DT_MASKS_GROUP) && dt_masks_group_marker(group)
       && g_list_length(group->points) == 2)
      member = group->points->next->data;
    if(!member || member->formid != form->formid || dt_develop_blend_mask_locked(mod->blend_params))
    {
      _seterr(err, "That instance does not have this single unlocked mask. Omit multi_priority to add a new adjustment.");
      return FALSE;
    }
  }
  else
  {
    if(!json_object_get_size(json_node_get_object(params)))
    {
      _seterr(err, "Choose at least one module parameter for a new adjustment.");
      return FALSE;
    }
    mod = dt_dev_module_duplicate(dev, mod);
    if(!mod)
    {
      _seterr(err, "Could not create a separate module instance.");
      return FALSE;
    }
    // The GUI normally initializes a duplicate after creating its controls.
    // Headless instances also need image-specific defaults before partial edits.
    dt_iop_reload_defaults(mod);
    g_strlcpy(mod->multi_name, form->name, sizeof(mod->multi_name));
    mod->multi_name_hand_edited = TRUE;
    member = dt_masks_group_insert_point(dev, mod, form);
    if(!member) { _seterr(err, "Could not link the selection."); return FALSE; }
    member->opacity = 1.0f;
    mod->blend_params->mask_mode = DEVELOP_MASK_ENABLED | DEVELOP_MASK_FLEXI;
  }
  size_t size = 0;
  g_autofree uint8_t *blob = _seed_and_apply(mod->so, mod->params,
                                              json_node_get_object(params), &size, err);
  if(!blob || size != mod->params_size) return FALSE;
  memcpy(mod->params, blob, size);
  if(invert)
  {
    if(json_node_get_boolean(invert)) member->state |= DT_MASKS_STATE_INVERSE;
    else member->state &= ~DT_MASKS_STATE_INVERSE;
  }
  if(!priority || has_opacity) mod->blend_params->opacity = opacity;
  mod->enabled = !enabled || json_node_get_boolean(enabled);
  dt_dev_add_masks_history_item_ext(dev, mod, mod->enabled, TRUE);
  json_object_set_string_member(out, "operation", op);
  json_object_set_int_member(out, "multi_priority", mod->multi_priority);
  json_object_set_boolean_member(out, "enabled", mod->enabled);
  json_object_set_double_member(out, "opacity", mod->blend_params->opacity);
  json_object_set_boolean_member(out, "invert", (member->state & DT_MASKS_STATE_INVERSE) != 0);
  return TRUE;
}

JsonObject *dt_bridge_mask_tool(const char *name, JsonObject *args, GByteArray *preview, char **err)
{
  if(!args) { _seterr(err, "Supply imgid."); return NULL; }
  const int imgid = _mask_int(args, "imgid", -1);
  if(imgid <= 0 || !_require_image(imgid, name, err)) return NULL;
  const gboolean create = !strcmp(name, "ai_segment");
  const gboolean refine = !strcmp(name, "ai_refine_mask");
  const gboolean list = !strcmp(name, "list_masks");
  const gboolean show = !strcmp(name, "preview_mask");
  const gboolean apply = !strcmp(name, "apply_mask");
  const gboolean rename = !strcmp(name, "rename_mask");
  const gboolean remove = !strcmp(name, "delete_mask");
  if(!list && !show && (_read_only || !dt_dtdata_enabled()))
  {
    _seterr(err, "Saving a mask needs a writable catalog and sidecars.");
    return NULL;
  }
  const char *label = _mask_string(args, "name");
  if((rename || (create && json_object_has_member(args, "name"))) && !_mask_name_valid(label))
  {
    _seterr(err, "Use a mask name of 1 to 96 UTF-8 bytes without control characters.");
    return NULL;
  }

  // The worker opens a private copy of the catalog for a single request.
  // Several darktable mask functions consult the active develop context.
  dt_develop_t *saved = darktable.develop;
  dt_develop_t dev;
  dt_dev_init(&dev, FALSE);
  dt_dev_load_image(&dev, imgid);
  dt_dev_pop_history_items_ext(&dev, dev.history_end);
  darktable.develop = &dev;
  g_autoptr(JsonObject) out = json_object_new();
  json_object_set_int_member(out, "imgid", imgid);
  if(list)
  {
    _mask_list(&dev, out);
    goto done;
  }
  dt_masks_form_t *form = NULL;
  dt_iop_module_t *manager = dt_iop_get_module_by_op_priority(dev.iop, "mask_manager", 0);
  if(!manager) { _seterr(err, "No native mask manager."); goto done; }
  if(create)
  {
    form = dt_masks_create(DT_MASKS_OBJECT);
    if(!form) { _seterr(err, "Cannot create AI object."); goto done; }
    // Each CLI call has a new process. Never let a repeated clock tick reuse an ID.
    while(dt_masks_get_from_id(&dev, form->formid)) form->formid++;
    if(label) g_strlcpy(form->name, label, sizeof(form->name));
    else dt_masks_assign_unique_name(&dev, form);
    dev.forms = g_list_append(dev.forms, form);
  }
  else
  {
    int id = _mask_int(args, "mask_id", 0);
    form = id > 0 ? dt_masks_get_from_id(&dev, id) : NULL;
    if(!form || !(form->type & DT_MASKS_OBJECT))
    {
      _seterr(err, "Choose an AI mask from list_masks for this image.");
      goto done;
    }
  }
  if(rename) g_strlcpy(form->name, label, sizeof(form->name));
  json_object_set_int_member(out, "mask_id", form->formid);
  json_object_set_string_member(out, "name", form->name);
  if(create || refine || show)
  {
    // Rendering needs the cache pipes initialized by dt_init, not the
    // request's history-only context.
    darktable.develop = saved;
    if(!_mask_select(&dev, form, args, show, out, preview, err) || show) goto done;
    darktable.develop = &dev;
  }
  dt_dev_history_seal(&dev, TRUE);
  if(remove)
  {
    if(_mask_linked(&dev, form))
    {
      _seterr(err, "Mask is linked to a module. Disable that adjustment with apply_mask instead.");
      goto done;
    }
    dev.forms = g_list_remove(dev.forms, form);
    // An empty GList cannot represent a new snapshot in darktable's history.
    // For a last, unused object, remove only that unreferenced object from
    // old snapshots. Never leave a dangling reference in a historical group.
    if(!dev.forms)
    {
      for(GList *l = dev.history; l; l = l->next)
      {
        dt_dev_history_item_t *h = l->data;
        dt_masks_form_t *old = dt_masks_get_from_id_ext(h->forms, form->formid);
        if(!old) continue;
        if(g_list_length(h->forms) != 1 || !(old->type & DT_MASKS_OBJECT))
        {
          _seterr(err, "This mask is retained by earlier history.");
          break;
        }
        h->forms = g_list_remove(h->forms, old);
        dt_masks_free_form(old);
      }
    }
    dt_masks_free_form(form);
    if(*err) goto done;
    json_object_set_boolean_member(out, "deleted", TRUE);
  }
  if(apply)
  {
    if(!_mask_apply(&dev, form, args, out, err))
    {
      if(!*err) _seterr(err, "Could not apply the mask.");
      goto done;
    }
  }
  else dt_dev_add_masks_history_item_ext(&dev, manager, FALSE, TRUE);

  dt_dev_write_history_ext(&dev, imgid);
  json_object_set_int_member(out, "history_end", dev.history_end);
  if(dt_image_write_sidecar_file(imgid)) _seterr(err, "Darktable could not write the edited history.");
done:
  darktable.develop = saved;
  dt_dev_cleanup(&dev);
  if(apply && !*err)
  {
    uint8_t *png = NULL;
    size_t size = 0;
    if(dt_bridge_render_png(NULL, imgid, 1024, 1024, NULL, FALSE, -1, &png, &size, err))
      g_byte_array_append(preview, png, size);
    else if(!*err) _seterr(err, "Could not render the adjustment.");
    g_free(png);
  }
  return *err ? NULL : g_steal_pointer(&out);
}
