#ifndef VPARE_PARSER_H
#define VPARE_PARSER_H

#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32)
  #if defined(VPARE_PARSER_STATIC)
    #define VPARE_API
  #elif defined(VPARE_PARSER_EXPORTS)
    #define VPARE_API __declspec(dllexport)
  #else
    #define VPARE_API __declspec(dllimport)
  #endif
#else
  #define VPARE_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef enum VpareImportKind {
    VPARE_IMPORT_SCHEDULE = 0,
    VPARE_IMPORT_CREDITS  = 1,
    VPARE_IMPORT_EXAMS    = 2
} VpareImportKind;

typedef struct VpareParseResult {
    int32_t ok;             /* 1 on success, 0 on error */
    char*   json_utf8;      /* UTF-8 JSON payload (free via vpare_free_result) */
    size_t  json_len;
    char*   error_utf8;     /* UTF-8 error message if ok == 0 */
    int32_t groups_count;
    int32_t items_count;
    int32_t warnings_count;
} VpareParseResult;

/* Normalized top-left-origin OCR word/line box (0.0..1.0) for grid-based table reconstruction */
typedef struct VpareOcrBox {
    float       x;
    float       y;
    float       width;
    float       height;
    const char* text_utf8;
} VpareOcrBox;

VPARE_API VpareParseResult vpare_parse_xlsx_bytes(
    const uint8_t* data,
    size_t size,
    VpareImportKind kind,
    const char* filename_utf8
);

VPARE_API VpareParseResult vpare_parse_xlsx_file(
    const char* path_utf8,
    VpareImportKind kind
);

VPARE_API VpareParseResult vpare_parse_text_payload(
    const char* payload_utf8,
    size_t size,
    VpareImportKind kind,
    const char* filename_utf8
);

/*
 * Detects horizontal/vertical table grid lines directly on an 8-bit grayscale page bitmap
 * and assigns each OCR box to its exact (row, col) cell, emitting a structured UTF-8 payload
 * with ===TABLE_START=== / tab-separated rows / ===TABLE_END=== markers suitable for
 * vpare_parse_text_payload(). Works on any OS (Windows, macOS < 26, Linux) with zero ML deps.
 * Caller must free the returned string via vpare_free_string().
 */
VPARE_API char* vpare_reconstruct_grid_page(
    const uint8_t* gray_pixels,
    size_t gray_len,
    int32_t width,
    int32_t height,
    const VpareOcrBox* boxes,
    size_t box_count
);

VPARE_API void vpare_free_string(char* str);

VPARE_API void vpare_free_result(VpareParseResult* result);

VPARE_API const char* vpare_parser_version(void);

#ifdef __cplusplus
}
#endif

#endif /* VPARE_PARSER_H */
