#include "vpare_parser.h"

#include <chrono>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <string>

int main(int argc, char** argv) {
    if (argc < 3) {
        std::fprintf(stderr, "Usage: %s <schedule|credits|exams> <input.xlsx> [output.json]\n", argv[0]);
        return 2;
    }

    VpareImportKind kind = VPARE_IMPORT_SCHEDULE;
    if (std::strcmp(argv[1], "schedule") == 0) kind = VPARE_IMPORT_SCHEDULE;
    else if (std::strcmp(argv[1], "credits") == 0) kind = VPARE_IMPORT_CREDITS;
    else if (std::strcmp(argv[1], "exams") == 0) kind = VPARE_IMPORT_EXAMS;
    else {
        std::fprintf(stderr, "Unknown kind: %s (expected schedule|credits|exams)\n", argv[1]);
        return 2;
    }

    auto t0 = std::chrono::steady_clock::now();
    VpareParseResult res = vpare_parse_xlsx_file(argv[2], kind);
    auto t1 = std::chrono::steady_clock::now();
    double ms = std::chrono::duration<double, std::milli>(t1 - t0).count();

    if (!res.ok) {
        std::fprintf(stderr, "ERROR (%.2f ms): %s\n", ms, res.error_utf8 ? res.error_utf8 : "unknown");
        vpare_free_result(&res);
        return 1;
    }

    std::fprintf(stderr, "OK (%.2f ms): groups=%d items=%d warnings=%d bytes=%zu\n",
                 ms, res.groups_count, res.items_count, res.warnings_count, res.json_len);

    if (argc >= 4) {
        std::ofstream ofs(argv[3], std::ios::binary);
        ofs.write(res.json_utf8, static_cast<std::streamsize>(res.json_len));
    } else {
        std::fwrite(res.json_utf8, 1, res.json_len, stdout);
    }

    vpare_free_result(&res);
    return 0;
}
