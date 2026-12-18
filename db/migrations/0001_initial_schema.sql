-- ============================================================================
-- MIRRORMERE INITIAL SCHEMA (Migration 0001)
-- SQLite 3 (WAL + STRICT + FTS5 + sqlite-vec)
-- Ordered topologically with zero forward foreign-key references.
-- ============================================================================

-- ============================================================================
-- DOMAIN 0: SCHEMA MIGRATIONS & APPLICATION SETTINGS
-- ============================================================================

CREATE TABLE IF NOT EXISTS schema_migrations (
    version         INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL,
    applied_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE app_settings (
    key             TEXT PRIMARY KEY,
    value_json      TEXT NOT NULL,
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

-- ============================================================================
-- DOMAIN 1: LIBRARIES, ASSETS, DEDUP, PAIRING, BURSTS & PROXIES
-- ============================================================================

CREATE TABLE libraries (
    id                  INTEGER PRIMARY KEY,
    name                TEXT NOT NULL,
    root_path           TEXT NOT NULL UNIQUE,
    is_available        INTEGER NOT NULL DEFAULT 1 CHECK (is_available IN (0, 1)),
    is_read_only        INTEGER NOT NULL DEFAULT 1 CHECK (is_read_only IN (0, 1)),
    allow_in_place_xmp  INTEGER NOT NULL DEFAULT 0 CHECK (allow_in_place_xmp IN (0, 1)),
    include_videos      INTEGER NOT NULL DEFAULT 1 CHECK (include_videos IN (0, 1)),
    ignore_globs_json   TEXT NOT NULL DEFAULT '["**/.sync/**","**/.dtrash/**","**/.comments/**","**/.git/**","**/*.aae","**/*.doentry","**/*.ini","**/*.pi2","**/*.dbf","**/*.cdx","**/*.fpt","**/*.html","**/*.pdf","**/*.zip","**/*.xml","**/*.thm"]',
    last_scan_at        TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE burst_groups (
    id                      INTEGER PRIMARY KEY,
    library_id              INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    started_at_utc          TEXT NOT NULL,
    ended_at_utc            TEXT NOT NULL,
    frame_count             INTEGER NOT NULL DEFAULT 0,
    representative_asset_id INTEGER,
    best_asset_id           INTEGER,
    selection_source        TEXT NOT NULL DEFAULT 'auto_sharpness'
                            CHECK (selection_source IN ('auto_sharpness', 'gemini_burst_score', 'user')),
    gemini_rationale        TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE assets (
    id                      INTEGER PRIMARY KEY,
    library_id              INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,

    -- Portable relative location inside library root (POSIX forward-slash)
    rel_path                TEXT NOT NULL,
    dir_path                TEXT NOT NULL,
    filename                TEXT NOT NULL,
    stem                    TEXT NOT NULL,
    ext                     TEXT NOT NULL,
    media_type              TEXT NOT NULL
                            CHECK (media_type IN ('photo', 'video', 'live_photo_motion', 'animated')),
    mime_type               TEXT NOT NULL,

    -- Filesystem fingerprint & move/rename detection
    file_size               INTEGER NOT NULL CHECK (file_size >= 0),
    mtime_ns                INTEGER NOT NULL,
    ctime_ns                INTEGER,
    dev_id                  INTEGER,
    inode                   INTEGER,
    quick_hash_64           INTEGER,
    sha256                  TEXT,

    -- Perceptual hashes for near-duplicate & burst grouping
    phash_64                INTEGER,
    dhash_64                INTEGER,
    phash_band0             INTEGER GENERATED ALWAYS AS ((phash_64 >> 48) & 65535) STORED,
    phash_band1             INTEGER GENERATED ALWAYS AS ((phash_64 >> 32) & 65535) STORED,

    -- Visual geometry & format metadata
    width                   INTEGER,
    height                  INTEGER,
    orientation             INTEGER NOT NULL DEFAULT 1 CHECK (orientation BETWEEN 1 AND 8),
    aspect_ratio            REAL,
    color_space             TEXT,
    bit_depth               INTEGER,
    is_hdr                  INTEGER NOT NULL DEFAULT 0 CHECK (is_hdr IN (0, 1)),
    is_raw                  INTEGER NOT NULL DEFAULT 0 CHECK (is_raw IN (0, 1)),
    duration_ms             INTEGER,

    -- Lifecycle & offline/missing file tracking
    status                  TEXT NOT NULL DEFAULT 'active'
                            CHECK (status IN ('active', 'missing', 'hidden_in_app', 'ignored')),
    first_seen_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_seen_at            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    missing_since           TEXT,

    -- Hot-path denormalized columns (keeps 125k+ virtualized grid to 1 index scan)
    captured_at_utc         TEXT NOT NULL,
    captured_tz_offset_min  INTEGER,
    captured_year           INTEGER NOT NULL,
    captured_month          INTEGER NOT NULL CHECK (captured_month BETWEEN 1 AND 12),
    captured_day            INTEGER NOT NULL CHECK (captured_day BETWEEN 1 AND 31),
    rating                  INTEGER NOT NULL DEFAULT 0 CHECK (rating BETWEEN 0 AND 5),
    flag                    TEXT NOT NULL DEFAULT 'none' CHECK (flag IN ('none', 'pick', 'reject')),
    color_label             TEXT CHECK (color_label IS NULL OR color_label IN ('red', 'yellow', 'green', 'blue', 'purple')),
    is_favorite             INTEGER NOT NULL DEFAULT 0 CHECK (is_favorite IN (0, 1)),
    user_caption            TEXT,
    burst_group_id          INTEGER REFERENCES burst_groups(id) ON DELETE SET NULL,
    primary_asset_id        INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    active_variant_id       INTEGER,

    -- Quick facet flags
    has_gps                 INTEGER NOT NULL DEFAULT 0 CHECK (has_gps IN (0, 1)),
    has_faces               INTEGER NOT NULL DEFAULT 0 CHECK (has_faces IN (0, 1)),
    has_vlm                 INTEGER NOT NULL DEFAULT 0 CHECK (has_vlm IN (0, 1)),
    has_parametric_edits    INTEGER NOT NULL DEFAULT 0 CHECK (has_parametric_edits IN (0, 1)),
    has_generative_variants INTEGER NOT NULL DEFAULT 0 CHECK (has_generative_variants IN (0, 1)),
    sharpness_score         REAL,

    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),

    UNIQUE (library_id, rel_path)
) STRICT;

CREATE TABLE asset_pairs (
    id                  INTEGER PRIMARY KEY,
    primary_asset_id    INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    secondary_asset_id  INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    pair_type           TEXT NOT NULL
                        CHECK (pair_type IN ('raw_jpeg', 'live_photo', 'exact_duplicate', 'near_duplicate')),
    similarity_score    REAL,
    detected_by         TEXT NOT NULL DEFAULT 'reconciler',
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'dismissed')),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (primary_asset_id != secondary_asset_id),
    UNIQUE (primary_asset_id, secondary_asset_id, pair_type)
) STRICT;

CREATE TABLE asset_external_sidecars (
    id               INTEGER PRIMARY KEY,
    asset_id         INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    library_id       INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    rel_path         TEXT NOT NULL,
    sidecar_type     TEXT NOT NULL CHECK (sidecar_type IN ('xmp_adobe', 'xmp_darktable', 'apple_aae', 'dxo_dop', 'other')),
    file_size        INTEGER NOT NULL,
    mtime_ns         INTEGER NOT NULL,
    sha256           TEXT,
    parsed_meta_json TEXT,
    discovered_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (library_id, rel_path)
) STRICT;

CREATE TABLE asset_proxies (
    asset_id         INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    tier             TEXT NOT NULL CHECK (tier IN ('micro_320', 'grid_640', 'loupe_2560', 'vlm_1024')),
    rel_path         TEXT NOT NULL,
    format           TEXT NOT NULL CHECK (format IN ('webp', 'jpeg', 'avif')),
    width            INTEGER NOT NULL,
    height           INTEGER NOT NULL,
    byte_size        INTEGER NOT NULL,
    color_space      TEXT NOT NULL DEFAULT 'sRGB',
    source_mtime_ns  INTEGER NOT NULL,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_accessed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (asset_id, tier)
) STRICT;

-- ============================================================================
-- DOMAIN 2: EXIF / IPTC / XMP METADATA
-- ============================================================================

CREATE TABLE asset_metadata (
    asset_id                INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,

    camera_make             TEXT,
    camera_model            TEXT,
    lens_make               TEXT,
    lens_model              TEXT,
    camera_serial           TEXT,

    focal_length_mm         REAL,
    focal_length_35mm       REAL,
    aperture_fnumber        REAL,
    shutter_speed_sec       REAL,
    shutter_display         TEXT,
    iso                     INTEGER,
    exposure_bias_ev        REAL,
    metering_mode           TEXT,
    flash_fired             INTEGER CHECK (flash_fired IS NULL OR flash_fired IN (0, 1)),
    white_balance_mode      TEXT,

    date_time_original_raw  TEXT,
    offset_time_original    TEXT,
    subsec_time             TEXT,
    date_source             TEXT NOT NULL DEFAULT 'mtime'
                            CHECK (date_source IN ('exif_original', 'exif_create', 'xmp', 'quicktime', 'filename', 'mtime')),

    gps_lat                 REAL CHECK (gps_lat IS NULL OR (gps_lat BETWEEN -90.0 AND 90.0)),
    gps_lon                 REAL CHECK (gps_lon IS NULL OR (gps_lon BETWEEN -180.0 AND 180.0)),
    gps_alt_m               REAL,
    gps_img_direction       REAL,
    gps_accuracy_m          REAL,

    title                   TEXT,
    caption                 TEXT,
    creator                 TEXT,
    copyright               TEXT,
    keywords_json           TEXT,
    icc_profile_name        TEXT,
    software                TEXT,

    video_codec             TEXT,
    audio_codec             TEXT,
    fps                     REAL,
    apple_content_id        TEXT,

    raw_exif_json           TEXT NOT NULL,
    extractor_version       TEXT NOT NULL,
    extracted_at            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

-- ============================================================================
-- DOMAIN 3: LOCATION HIERARCHY & PROVENANCE
-- ============================================================================

CREATE TABLE asset_locations (
    asset_id                    INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    geoname_id                  INTEGER,

    country_code                TEXT,
    country_name                TEXT,
    admin1_name                 TEXT,
    admin2_name                 TEXT,
    city_name                   TEXT,
    neighborhood_or_landmark    TEXT,
    display_path                TEXT NOT NULL,

    resolved_lat                REAL,
    resolved_lon                REAL,
    distance_km                 REAL,

    source                      TEXT NOT NULL
                                CHECK (source IN ('exif_gps', 'vlm_inferred', 'user_override')),
    confidence                  REAL NOT NULL DEFAULT 1.0 CHECK (confidence BETWEEN 0.0 AND 1.0),
    vlm_annotation_id           INTEGER,
    is_user_locked              INTEGER NOT NULL DEFAULT 0 CHECK (is_user_locked IN (0, 1)),

    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

-- ============================================================================
-- DOMAIN 4: AI MODEL REGISTRY, VERSIONED VLM ANNOTATIONS & HYBRID SEARCH
-- ============================================================================

CREATE TABLE ai_model_configs (
    id              INTEGER PRIMARY KEY,
    provider        TEXT NOT NULL CHECK (provider IN ('llama_server', 'onnx_local', 'gemini')),
    model_id        TEXT NOT NULL,
    task_type       TEXT NOT NULL CHECK (task_type IN ('vlm_tag', 'text_embed', 'image_embed', 'face_embed', 'cloud_critique', 'cloud_edit')),
    prompt_version  TEXT NOT NULL DEFAULT 'v1',
    schema_version  TEXT NOT NULL DEFAULT 'v1',
    embedding_dim   INTEGER,
    config_json     TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (provider, model_id, task_type, prompt_version, schema_version)
) STRICT;

CREATE TABLE vlm_annotations (
    id                      INTEGER PRIMARY KEY,
    asset_id                INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    model_config_id         INTEGER NOT NULL REFERENCES ai_model_configs(id),
    is_active               INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),

    scene_summary           TEXT NOT NULL,
    tags_json               TEXT NOT NULL DEFAULT '[]',
    subjects_json           TEXT NOT NULL DEFAULT '[]',
    objects_json            TEXT NOT NULL DEFAULT '[]',
    setting                 TEXT CHECK (setting IS NULL OR setting IN ('indoor', 'outdoor', 'studio', 'vehicle', 'underwater', 'other')),
    lighting                TEXT CHECK (lighting IS NULL OR lighting IN ('golden_hour', 'daylight', 'harsh_sun', 'overcast', 'blue_hour', 'night', 'artificial', 'backlit', 'low_light')),
    mood_json               TEXT NOT NULL DEFAULT '[]',
    dominant_colors_json    TEXT NOT NULL DEFAULT '[]',
    ocr_text                TEXT,

    inferred_location_json  TEXT,
    vlm_location_confidence REAL CHECK (vlm_location_confidence IS NULL OR (vlm_location_confidence BETWEEN 0.0 AND 1.0)),

    quality_sharpness       TEXT CHECK (quality_sharpness IS NULL OR quality_sharpness IN ('sharp', 'slightly_soft', 'motion_blur', 'out_of_focus')),
    quality_exposure        TEXT CHECK (quality_exposure IS NULL OR quality_exposure IN ('balanced', 'underexposed', 'overexposed', 'high_contrast')),
    quality_framing         TEXT CHECK (quality_framing IS NULL OR quality_framing IN ('strong', 'adequate', 'clipped_subject', 'tilted_horizon', 'cluttered')),
    is_screenshot_or_doc    INTEGER NOT NULL DEFAULT 0 CHECK (is_screenshot_or_doc IN (0, 1)),
    aesthetic_tier          INTEGER CHECK (aesthetic_tier IS NULL OR aesthetic_tier BETWEEN 1 AND 5),

    raw_response_json       TEXT NOT NULL,
    proxy_tier_used         TEXT NOT NULL DEFAULT 'vlm_1024',
    inference_ms            INTEGER,
    prompt_tokens           INTEGER,
    completion_tokens       INTEGER,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),

    UNIQUE (asset_id, model_config_id)
) STRICT;

CREATE TABLE tags (
    id              INTEGER PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    category        TEXT NOT NULL DEFAULT 'general'
                    CHECK (category IN ('general', 'object', 'subject', 'lighting', 'mood', 'quality_flag', 'user'))
) STRICT;

CREATE TABLE asset_tags (
    asset_id        INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    tag_id          INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    source          TEXT NOT NULL CHECK (source IN ('vlm', 'exif_iptc', 'user')),
    confidence      REAL NOT NULL DEFAULT 1.0 CHECK (confidence BETWEEN 0.0 AND 1.0),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (asset_id, tag_id, source)
) STRICT;

CREATE TABLE asset_search_docs (
    asset_id        INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    title_caption   TEXT NOT NULL DEFAULT '',
    vlm_description TEXT NOT NULL DEFAULT '',
    tags_text       TEXT NOT NULL DEFAULT '',
    people_names    TEXT NOT NULL DEFAULT '',
    location_text   TEXT NOT NULL DEFAULT '',
    camera_text     TEXT NOT NULL DEFAULT '',
    path_text       TEXT NOT NULL DEFAULT '',
    ocr_text        TEXT NOT NULL DEFAULT '',
    doc_sha256      TEXT NOT NULL,
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE VIRTUAL TABLE fts_assets USING fts5(
    title_caption,
    vlm_description,
    tags_text,
    people_names,
    location_text,
    camera_text,
    path_text,
    ocr_text,
    content='asset_search_docs',
    content_rowid='asset_id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER trg_asset_search_docs_ai AFTER INSERT ON asset_search_docs BEGIN
    INSERT INTO fts_assets(rowid, title_caption, vlm_description, tags_text, people_names, location_text, camera_text, path_text, ocr_text)
    VALUES (new.asset_id, new.title_caption, new.vlm_description, new.tags_text, new.people_names, new.location_text, new.camera_text, new.path_text, new.ocr_text);
END;

CREATE TRIGGER trg_asset_search_docs_ad AFTER DELETE ON asset_search_docs BEGIN
    INSERT INTO fts_assets(fts_assets, rowid, title_caption, vlm_description, tags_text, people_names, location_text, camera_text, path_text, ocr_text)
    VALUES ('delete', old.asset_id, old.title_caption, old.vlm_description, old.tags_text, old.people_names, old.location_text, old.camera_text, old.path_text, old.ocr_text);
END;

CREATE TRIGGER trg_asset_search_docs_au AFTER UPDATE ON asset_search_docs BEGIN
    INSERT INTO fts_assets(fts_assets, rowid, title_caption, vlm_description, tags_text, people_names, location_text, camera_text, path_text, ocr_text)
    VALUES ('delete', old.asset_id, old.title_caption, old.vlm_description, old.tags_text, old.people_names, old.location_text, old.camera_text, old.path_text, old.ocr_text);
    INSERT INTO fts_assets(rowid, title_caption, vlm_description, tags_text, people_names, location_text, camera_text, path_text, ocr_text)
    VALUES (new.asset_id, new.title_caption, new.vlm_description, new.tags_text, new.people_names, new.location_text, new.camera_text, new.path_text, new.ocr_text);
END;

CREATE TABLE asset_text_embeddings (
    asset_id        INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    model_config_id INTEGER NOT NULL REFERENCES ai_model_configs(id),
    doc_sha256      TEXT NOT NULL,
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

-- captured_year and library_id are standard vec0 metadata columns (supporting BETWEEN range pushdown)
CREATE VIRTUAL TABLE vec_text_embeddings USING vec0(
    asset_id         INTEGER PRIMARY KEY,
    embedding        float[384] distance_metric=cosine,
    library_id       INTEGER,
    captured_year    INTEGER,
    media_type       TEXT,
    +model_config_id INTEGER
);

-- ============================================================================
-- DOMAIN 5: PEOPLE, INSIGHTFACE/ARCFACE CLUSTERING & HITL AUDIT/UNDO
-- ============================================================================

CREATE TABLE people (
    id                      INTEGER PRIMARY KEY,
    display_name            TEXT NOT NULL,
    sort_name               TEXT NOT NULL,
    aliases_json            TEXT NOT NULL DEFAULT '[]',
    birth_year              INTEGER,
    notes                   TEXT,
    cover_face_id           INTEGER,
    is_hidden               INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0, 1)),
    merged_into_person_id   INTEGER REFERENCES people(id) ON DELETE SET NULL,
    confirmed_face_count    INTEGER NOT NULL DEFAULT 0,
    auto_face_count         INTEGER NOT NULL DEFAULT 0,
    centroid_updated_at     TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE face_clusters (
    id                      INTEGER PRIMARY KEY,
    person_id               INTEGER REFERENCES people(id) ON DELETE SET NULL,
    algorithm               TEXT NOT NULL CHECK (algorithm IN ('hdbscan', 'chinese_whispers', 'centroid_assign', 'manual_split')),
    cluster_version         INTEGER NOT NULL DEFAULT 1,
    representative_face_id  INTEGER,
    face_count              INTEGER NOT NULL DEFAULT 0,
    cohesion_score          REAL,
    status                  TEXT NOT NULL DEFAULT 'unreviewed'
                            CHECK (status IN ('unreviewed', 'named', 'ignored', 'merged', 'split')),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE face_detections (
    id                      INTEGER PRIMARY KEY,
    asset_id                INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    model_config_id         INTEGER NOT NULL REFERENCES ai_model_configs(id),

    bbox_x                  REAL NOT NULL CHECK (bbox_x BETWEEN 0.0 AND 1.0),
    bbox_y                  REAL NOT NULL CHECK (bbox_y BETWEEN 0.0 AND 1.0),
    bbox_w                  REAL NOT NULL CHECK (bbox_w > 0.0 AND bbox_w <= 1.0),
    bbox_h                  REAL NOT NULL CHECK (bbox_h > 0.0 AND bbox_h <= 1.0),
    landmarks_5pt_json      TEXT NOT NULL,

    det_score               REAL NOT NULL CHECK (det_score BETWEEN 0.0 AND 1.0),
    quality_score           REAL NOT NULL CHECK (quality_score BETWEEN 0.0 AND 1.0),
    cluster_eligible        INTEGER NOT NULL DEFAULT 1 CHECK (cluster_eligible IN (0, 1)),
    face_pixel_size         INTEGER,
    yaw_deg                 REAL,
    pitch_deg               REAL,
    roll_deg                REAL,
    face_crop_rel_path      TEXT,

    embedding_f32           BLOB NOT NULL CHECK (length(embedding_f32) = 2048),

    cluster_id              INTEGER REFERENCES face_clusters(id) ON DELETE SET NULL,
    person_id               INTEGER REFERENCES people(id) ON DELETE SET NULL,
    assignment_state        TEXT NOT NULL DEFAULT 'unassigned'
                            CHECK (assignment_state IN (
                                'unassigned',
                                'auto_suggested',
                                'auto_assigned',
                                'user_confirmed',
                                'user_rejected',
                                'ignored_non_face'
                            )),
    assignment_confidence   REAL CHECK (assignment_confidence IS NULL OR (assignment_confidence BETWEEN 0.0 AND 1.0)),
    is_exemplar             INTEGER NOT NULL DEFAULT 0 CHECK (is_exemplar IN (0, 1)),

    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE person_prototypes (
    id                  INTEGER PRIMARY KEY,
    person_id           INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    prototype_type      TEXT NOT NULL CHECK (prototype_type IN ('primary_centroid', 'era_subcentroid', 'user_exemplar')),
    source_face_id      INTEGER REFERENCES face_detections(id) ON DELETE CASCADE,
    era_year_start      INTEGER,
    era_year_end        INTEGER,
    sample_count        INTEGER NOT NULL DEFAULT 1,
    embedding_f32       BLOB NOT NULL CHECK (length(embedding_f32) = 2048),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE person_negative_constraints (
    face_id             INTEGER NOT NULL REFERENCES face_detections(id) ON DELETE CASCADE,
    rejected_person_id  INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (face_id, rejected_person_id)
) STRICT;

CREATE TABLE face_audit_log (
    id                  INTEGER PRIMARY KEY,
    batch_uuid          TEXT NOT NULL,
    action              TEXT NOT NULL CHECK (action IN (
                            'name_cluster', 'assign_person', 'confirm_face', 'reject_face',
                            'ignore_face', 'merge_people', 'split_cluster', 'rename_person',
                            'set_cover', 'pin_exemplar', 'unpin_exemplar', 'undo'
                        )),
    actor               TEXT NOT NULL DEFAULT 'user' CHECK (actor IN ('user', 'pipeline')),
    target_person_id    INTEGER REFERENCES people(id) ON DELETE SET NULL,
    target_cluster_id   INTEGER REFERENCES face_clusters(id) ON DELETE SET NULL,
    target_face_id      INTEGER REFERENCES face_detections(id) ON DELETE SET NULL,
    before_state_json   TEXT NOT NULL,
    after_state_json    TEXT NOT NULL,
    reverted_by_log_id  INTEGER REFERENCES face_audit_log(id) ON DELETE SET NULL,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE VIRTUAL TABLE vec_face_embeddings USING vec0(
    face_id             INTEGER PRIMARY KEY,
    embedding           float[512] distance_metric=cosine,
    person_id           INTEGER,
    assignment_state    TEXT,
    +asset_id           INTEGER
);

CREATE VIRTUAL TABLE vec_person_centroids USING vec0(
    prototype_id        INTEGER PRIMARY KEY,
    embedding           float[512] distance_metric=cosine,
    person_id           INTEGER,
    +prototype_type     TEXT
);

-- ============================================================================
-- DOMAIN 8: CLOUD PRIVACY & COST GUARDRAIL (Created before Domains 6, 7, 9)
-- ============================================================================

CREATE TABLE ai_approvals (
    id                      INTEGER PRIMARY KEY,
    scope_type              TEXT NOT NULL CHECK (scope_type IN ('asset', 'batch', 'burst', 'collection', 'book')),
    operation_type          TEXT NOT NULL CHECK (operation_type IN (
                                'cloud_burst_score',
                                'cloud_edit_propose',
                                'cloud_book_curate',
                                'cloud_cleanup_nano'
                            )),
    provider                TEXT NOT NULL DEFAULT 'gemini',
    model_id                TEXT NOT NULL,
    proxy_tier              TEXT NOT NULL DEFAULT 'vlm_1024'
                            CHECK (proxy_tier IN ('micro_320', 'grid_640', 'vlm_1024', 'loupe_2560')),
    max_proxy_long_edge     INTEGER NOT NULL DEFAULT 1024 CHECK (max_proxy_long_edge <= 2560),
    asset_count             INTEGER NOT NULL CHECK (asset_count >= 1),
    asset_ids_json          TEXT NOT NULL,
    estimated_input_tokens  INTEGER NOT NULL DEFAULT 0,
    estimated_output_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd      REAL NOT NULL CHECK (estimated_cost_usd >= 0.0),
    max_budget_usd          REAL NOT NULL CHECK (max_budget_usd >= estimated_cost_usd),
    status                  TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'consumed')),
    approved_at             TEXT,
    expires_at              TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE ai_usage_ledger (
    id                      INTEGER PRIMARY KEY,
    approval_id             INTEGER NOT NULL REFERENCES ai_approvals(id),
    asset_id                INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    job_id                  INTEGER,
    provider                TEXT NOT NULL,
    model_id                TEXT NOT NULL,
    operation_type          TEXT NOT NULL,
    proxy_width             INTEGER,
    proxy_height            INTEGER,
    proxy_bytes             INTEGER,
    input_tokens            INTEGER NOT NULL DEFAULT 0,
    output_tokens           INTEGER NOT NULL DEFAULT 0,
    image_tokens            INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd      REAL NOT NULL CHECK (estimated_cost_usd >= 0.0),
    latency_ms              INTEGER,
    http_status             INTEGER,
    status                  TEXT NOT NULL CHECK (status IN ('succeeded', 'failed', 'blocked_offline', 'blocked_budget')),
    error_message           TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TRIGGER trg_ai_usage_ledger_no_update BEFORE UPDATE ON ai_usage_ledger BEGIN
    SELECT RAISE(ABORT, 'ai_usage_ledger is append-only');
END;

CREATE TRIGGER trg_ai_usage_ledger_no_delete BEFORE DELETE ON ai_usage_ledger BEGIN
    SELECT RAISE(ABORT, 'ai_usage_ledger is append-only');
END;

-- ============================================================================
-- DOMAIN 6: DUAL-TRACK EDITS (PARAMETRIC + GENERATIVE VARIANTS)
-- ============================================================================

CREATE TABLE edit_proposals (
    id                      INTEGER PRIMARY KEY,
    asset_id                INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    track                   TEXT NOT NULL CHECK (track IN ('parametric', 'generative_cleanup')),
    source                  TEXT NOT NULL CHECK (source IN ('gemini', 'user', 'preset', 'local_auto')),
    model_config_id         INTEGER REFERENCES ai_model_configs(id),
    approval_id             INTEGER REFERENCES ai_approvals(id),
    title                   TEXT NOT NULL,
    rationale               TEXT,
    status                  TEXT NOT NULL DEFAULT 'proposed'
                            CHECK (status IN ('proposed', 'accepted', 'rejected', 'superseded')),
    recipe_schema_version   TEXT DEFAULT 'v1',
    recipe_json             TEXT,
    generative_plan_json    TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    decided_at              TEXT,
    CHECK (source != 'gemini' OR approval_id IS NOT NULL)
) STRICT;

CREATE TABLE asset_edit_stacks (
    id                      INTEGER PRIMARY KEY,
    asset_id                INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    version                 INTEGER NOT NULL CHECK (version >= 1),
    parent_version_id       INTEGER REFERENCES asset_edit_stacks(id) ON DELETE SET NULL,
    base_proposal_id        INTEGER REFERENCES edit_proposals(id) ON DELETE SET NULL,
    is_active               INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    recipe_schema_version   TEXT NOT NULL DEFAULT 'v1',
    recipe_json             TEXT NOT NULL,
    xmp_content_sha256      TEXT,
    shadow_xmp_rel_path     TEXT,
    last_exported_xmp_at    TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (asset_id, version)
) STRICT;

CREATE TABLE asset_variants (
    id                      INTEGER PRIMARY KEY,
    asset_id                INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    parent_variant_id       INTEGER REFERENCES asset_variants(id) ON DELETE SET NULL,
    variant_type            TEXT NOT NULL CHECK (variant_type IN ('generative_cleanup', 'rendered_export')),
    proposal_id             INTEGER REFERENCES edit_proposals(id) ON DELETE SET NULL,
    approval_id             INTEGER REFERENCES ai_approvals(id),
    usage_ledger_id         INTEGER REFERENCES ai_usage_ledger(id),
    model_id                TEXT,
    instruction_prompt      TEXT,
    mask_json               TEXT,
    rel_path                TEXT NOT NULL UNIQUE,
    format                  TEXT NOT NULL CHECK (format IN ('png', 'webp', 'jpeg', 'tiff')),
    width                   INTEGER NOT NULL,
    height                  INTEGER NOT NULL,
    byte_size               INTEGER NOT NULL,
    sha256                  TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'proposed'
                            CHECK (status IN ('proposed', 'accepted', 'rejected', 'deleted')),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    decided_at              TEXT,
    CHECK (variant_type != 'generative_cleanup' OR approval_id IS NOT NULL)
) STRICT;

-- ============================================================================
-- DOMAIN 7: COLLECTIONS, SMART COLLECTIONS, TRIPS, ON THIS DAY & PHOTO BOOKS
-- ============================================================================

CREATE TABLE collections (
    id                      INTEGER PRIMARY KEY,
    slug                    TEXT NOT NULL UNIQUE,
    title                   TEXT NOT NULL,
    description             TEXT,
    collection_type         TEXT NOT NULL
                            CHECK (collection_type IN ('manual', 'smart', 'trip', 'ai_curated')),
    smart_query_json        TEXT,
    cover_asset_id          INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    date_start_utc          TEXT,
    date_end_utc            TEXT,
    primary_location_text   TEXT,
    trip_centroid_lat       REAL,
    trip_centroid_lon       REAL,
    sort_mode               TEXT NOT NULL DEFAULT 'captured_asc'
                            CHECK (sort_mode IN ('manual', 'captured_asc', 'captured_desc', 'rating_desc', 'filename_asc')),
    is_pinned               INTEGER NOT NULL DEFAULT 0 CHECK (is_pinned IN (0, 1)),
    approval_id             INTEGER REFERENCES ai_approvals(id),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE collection_assets (
    collection_id           INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    asset_id                INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    sort_order              REAL NOT NULL DEFAULT 0.0,
    added_by                TEXT NOT NULL DEFAULT 'user'
                            CHECK (added_by IN ('user', 'trip_detector', 'gemini_curator')),
    caption_override        TEXT,
    added_at                TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (collection_id, asset_id)
) STRICT;

CREATE TABLE memory_dismissals (
    id                      INTEGER PRIMARY KEY,
    asset_id                INTEGER REFERENCES assets(id) ON DELETE CASCADE,
    month_day               TEXT,
    year                    INTEGER,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE photo_books (
    id                          INTEGER PRIMARY KEY,
    title                       TEXT NOT NULL,
    subtitle                    TEXT,
    collection_id               INTEGER REFERENCES collections(id) ON DELETE SET NULL,
    theme_slug                  TEXT NOT NULL DEFAULT 'minimal_gallery',
    page_width_mm               REAL NOT NULL DEFAULT 280.0,
    page_height_mm              REAL NOT NULL DEFAULT 216.0,
    bleed_mm                    REAL NOT NULL DEFAULT 3.0,
    target_dpi                  INTEGER NOT NULL DEFAULT 300,
    narrative_arc_json          TEXT NOT NULL DEFAULT '{"chapters":[]}',
    color_harmony_palette_json  TEXT,
    approval_id                 INTEGER REFERENCES ai_approvals(id),
    status                      TEXT NOT NULL DEFAULT 'draft'
                                CHECK (status IN ('draft', 'ready', 'exported')),
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE photo_book_spreads (
    id                          INTEGER PRIMARY KEY,
    book_id                     INTEGER NOT NULL REFERENCES photo_books(id) ON DELETE CASCADE,
    spread_index                INTEGER NOT NULL CHECK (spread_index >= 0),
    spread_type                 TEXT NOT NULL DEFAULT 'content'
                                CHECK (spread_type IN ('cover', 'title', 'chapter_opener', 'content', 'full_bleed', 'back_cover')),
    layout_template_id          TEXT NOT NULL,
    chapter_title               TEXT,
    chapter_order               INTEGER,
    background_hex              TEXT NOT NULL DEFAULT '#FAF9F6',
    color_harmony_score         REAL CHECK (color_harmony_score IS NULL OR (color_harmony_score BETWEEN 0.0 AND 1.0)),
    dominant_palette_json       TEXT,
    narrative_note              TEXT,
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (book_id, spread_index)
) STRICT;

CREATE TABLE photo_book_slots (
    id                  INTEGER PRIMARY KEY,
    spread_id           INTEGER NOT NULL REFERENCES photo_book_spreads(id) ON DELETE CASCADE,
    slot_index          INTEGER NOT NULL CHECK (slot_index >= 0),
    asset_id            INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    variant_id          INTEGER REFERENCES asset_variants(id) ON DELETE SET NULL,
    crop_rect_json      TEXT,
    caption             TEXT,
    caption_position    TEXT NOT NULL DEFAULT 'below' CHECK (caption_position IN ('none', 'below', 'side', 'overlay')),
    caption_source      TEXT NOT NULL DEFAULT 'user' CHECK (caption_source IN ('user', 'vlm', 'gemini_curator')),
    effective_dpi       INTEGER,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (spread_id, slot_index)
) STRICT;

-- ============================================================================
-- DOMAIN 9: BACKGROUND JOB QUEUE, LANE CONTROL & SCAN TELEMETRY
-- ============================================================================

CREATE TABLE pipeline_lanes (
    lane                    TEXT PRIMARY KEY
                            CHECK (lane IN ('ui_urgent', 'ingest_fast', 'thumbs', 'face_cpu', 'vlm_local', 'cloud_optin')),
    lane_order              INTEGER NOT NULL UNIQUE,
    state                   TEXT NOT NULL DEFAULT 'running'
                            CHECK (state IN ('running', 'paused_user', 'paused_circuit_breaker', 'paused_offline')),
    concurrency_limit       INTEGER NOT NULL CHECK (concurrency_limit >= 1),
    circuit_state           TEXT NOT NULL DEFAULT 'closed'
                            CHECK (circuit_state IN ('closed', 'open', 'half_open')),
    circuit_open_until      INTEGER,
    consecutive_failures    INTEGER NOT NULL DEFAULT 0,
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE TABLE jobs (
    id                  INTEGER PRIMARY KEY,
    lane                TEXT NOT NULL REFERENCES pipeline_lanes(lane),
    job_type            TEXT NOT NULL CHECK (job_type IN (
                            'scan_dir', 'ingest_asset', 'exif_extract', 'hash_compute',
                            'geonames_resolve', 'thumb_gen', 'burst_group',
                            'face_detect', 'face_cluster', 'vlm_tag', 'text_embed',
                            'cloud_burst_score', 'cloud_edit_propose', 'cloud_book_curate',
                            'cloud_cleanup_nano', 'xmp_export'
                        )),
    priority            INTEGER NOT NULL DEFAULT 100,
    asset_id            INTEGER REFERENCES assets(id) ON DELETE CASCADE,
    approval_id         INTEGER REFERENCES ai_approvals(id),
    dedupe_key          TEXT NOT NULL,
    payload_json        TEXT NOT NULL DEFAULT '{}',
    status              TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued', 'leased', 'running', 'paused', 'succeeded', 'failed', 'dead_letter', 'cancelled')),
    attempts            INTEGER NOT NULL DEFAULT 0,
    max_attempts        INTEGER NOT NULL DEFAULT 5,
    run_after           INTEGER NOT NULL DEFAULT 0,
    worker_id           TEXT,
    leased_at           INTEGER,
    lease_expires_at    INTEGER,
    heartbeat_at        INTEGER,
    error_code          TEXT,
    last_error          TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    completed_at        TEXT,

    CHECK (lane != 'cloud_optin' OR approval_id IS NOT NULL)
) STRICT;

CREATE TABLE scan_runs (
    id                  INTEGER PRIMARY KEY,
    library_id          INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    trigger_source      TEXT NOT NULL CHECK (trigger_source IN ('startup', 'manual', 'watcher_reconcile', 'periodic')),
    status              TEXT NOT NULL CHECK (status IN ('running', 'completed', 'cancelled', 'failed')),
    files_scanned       INTEGER NOT NULL DEFAULT 0,
    files_added         INTEGER NOT NULL DEFAULT 0,
    files_moved         INTEGER NOT NULL DEFAULT 0,
    files_modified      INTEGER NOT NULL DEFAULT 0,
    files_missing       INTEGER NOT NULL DEFAULT 0,
    started_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    completed_at        TEXT
) STRICT;

-- ============================================================================
-- INDEXES
-- ============================================================================

CREATE INDEX idx_assets_timeline_active
    ON assets(captured_at_utc DESC, id DESC)
    WHERE status = 'active' AND primary_asset_id IS NULL;

CREATE INDEX idx_assets_dir_timeline
    ON assets(library_id, dir_path, captured_at_utc DESC, id DESC)
    WHERE status = 'active';

CREATE INDEX idx_assets_on_this_day
    ON assets(captured_month, captured_day, captured_year DESC, rating DESC, id DESC)
    WHERE status = 'active' AND primary_asset_id IS NULL;

CREATE INDEX idx_assets_inode_move     ON assets(library_id, dev_id, inode) WHERE inode IS NOT NULL;
CREATE INDEX idx_assets_quickhash_move ON assets(library_id, file_size, quick_hash_64) WHERE quick_hash_64 IS NOT NULL;
CREATE INDEX idx_assets_sha256         ON assets(sha256) WHERE sha256 IS NOT NULL;
CREATE INDEX idx_assets_stem_dir       ON assets(library_id, dir_path, stem);
CREATE INDEX idx_assets_missing        ON assets(library_id, missing_since) WHERE status = 'missing';
CREATE INDEX idx_asset_pairs_secondary ON asset_pairs(secondary_asset_id, pair_type) WHERE status = 'active';

CREATE INDEX idx_assets_phash_band0    ON assets(phash_band0) WHERE phash_64 IS NOT NULL;
CREATE INDEX idx_assets_phash_band1    ON assets(phash_band1) WHERE phash_64 IS NOT NULL;

CREATE INDEX idx_assets_favorites      ON assets(captured_at_utc DESC, id DESC) WHERE status = 'active' AND is_favorite = 1;
CREATE INDEX idx_assets_rating         ON assets(rating DESC, captured_at_utc DESC) WHERE status = 'active' AND rating > 0;
CREATE INDEX idx_assets_burst          ON assets(burst_group_id, captured_at_utc ASC) WHERE burst_group_id IS NOT NULL;
CREATE INDEX idx_assets_needs_vlm      ON assets(id) WHERE status = 'active' AND media_type = 'photo' AND has_vlm = 0;
CREATE INDEX idx_assets_needs_faces    ON assets(id) WHERE status = 'active' AND media_type = 'photo' AND has_faces = 0;

CREATE INDEX idx_asset_proxies_lru     ON asset_proxies(tier, last_accessed_at ASC);

CREATE INDEX idx_meta_camera           ON asset_metadata(camera_make, camera_model);
CREATE INDEX idx_meta_lens             ON asset_metadata(lens_model);
CREATE INDEX idx_meta_apple_cid        ON asset_metadata(apple_content_id) WHERE apple_content_id IS NOT NULL;
CREATE INDEX idx_locations_hierarchy   ON asset_locations(country_code, admin1_name, city_name);
CREATE INDEX idx_locations_source      ON asset_locations(source);

CREATE UNIQUE INDEX uq_vlm_active_per_asset ON vlm_annotations(asset_id) WHERE is_active = 1;
CREATE INDEX idx_asset_tags_tag_asset  ON asset_tags(tag_id, asset_id);

CREATE INDEX idx_faces_asset           ON face_detections(asset_id);
CREATE INDEX idx_faces_person_state    ON face_detections(person_id, assignment_state, quality_score DESC);
CREATE INDEX idx_faces_cluster         ON face_detections(cluster_id, quality_score DESC);
CREATE INDEX idx_faces_unassigned      ON face_detections(id) WHERE assignment_state = 'unassigned';
CREATE INDEX idx_prototypes_person     ON person_prototypes(person_id, prototype_type);
CREATE INDEX idx_face_audit_batch      ON face_audit_log(batch_uuid, id DESC);

CREATE UNIQUE INDEX uq_edit_stack_active ON asset_edit_stacks(asset_id) WHERE is_active = 1;
CREATE INDEX idx_edit_proposals_asset  ON edit_proposals(asset_id, status, created_at DESC);
CREATE INDEX idx_variants_asset        ON asset_variants(asset_id, status, created_at DESC);
CREATE INDEX idx_collection_assets_ord ON collection_assets(collection_id, sort_order ASC);
CREATE INDEX idx_collection_assets_rev ON collection_assets(asset_id);
CREATE INDEX idx_book_slots_asset      ON photo_book_slots(asset_id) WHERE asset_id IS NOT NULL;

CREATE INDEX idx_ai_ledger_month       ON ai_usage_ledger(created_at DESC, provider, status);
CREATE INDEX idx_ai_approvals_status   ON ai_approvals(status, expires_at);
CREATE INDEX idx_jobs_dequeue          ON jobs(lane, priority ASC, run_after ASC, id ASC) WHERE status = 'queued';
CREATE INDEX idx_jobs_lease_expiry     ON jobs(lease_expires_at ASC) WHERE status IN ('leased', 'running');
CREATE INDEX idx_jobs_asset            ON jobs(asset_id) WHERE asset_id IS NOT NULL;
CREATE UNIQUE INDEX uq_jobs_active_dedupe
    ON jobs(dedupe_key)
    WHERE status IN ('queued', 'leased', 'running', 'paused');

-- ============================================================================
-- SEED DATA: PIPELINE LANES & DEFAULT APPLICATION SETTINGS
-- ============================================================================

INSERT OR IGNORE INTO pipeline_lanes (lane, lane_order, state, concurrency_limit, circuit_state, circuit_open_until, consecutive_failures) VALUES
    ('ui_urgent',   10, 'running', 2, 'closed', NULL, 0),
    ('ingest_fast', 20, 'running', 5, 'closed', NULL, 0),
    ('thumbs',      30, 'running', 4, 'closed', NULL, 0),
    ('face_cpu',    40, 'running', 2, 'closed', NULL, 0),
    ('vlm_local',   50, 'running', 1, 'closed', NULL, 0),
    ('cloud_optin', 60, 'running', 2, 'closed', NULL, 0);

INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('offline_mode',                'false'),
    ('settings_version',            '1'),
    ('xmp_export_mode',             'export_bundle'),
    ('geonames_enrich_landmarks',   'true'),
    ('vlm_backfill_policy',         'prefer_loaded_vision'),
    ('vlm_allow_model_swap',        'false'),
    ('vlm_base_url',                'http://127.0.0.1:1234'),
    ('vlm_pinned_model',            'qwen/qwen3.5-4b'),
    ('vlm_yield_on_busy',           'true'),
    ('vlm_missing_gps_fallback',    'true'),
    ('vlm_location_min_confidence', '0.75'),
    ('cloud_model_default',         'gemini-4-neon'),
    ('cloud_model_cleanup',         'gemini-nano-banana-3'),
    ('cloud_monthly_budget_usd',    '10.0'),
    ('cloud_max_proxy_long_edge',   '1024'),
    ('proxy_cache_max_gib',         '30'),
    ('face_cpu_threads',            '4'),
    ('face_auto_assign_threshold',  '0.62'),
    ('face_suggest_threshold',      '0.52'),
    ('performance_profile',         'auto'),
    ('pause_on_battery',            'true'),
    ('theme_mode',                  'omarchy'),
    ('live_photo_stacking',         'true'),
    ('grid_density',                'comfortable');
