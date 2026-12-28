#if !defined(VPARE_PARSER_STATIC) && !defined(VPARE_PARSER_EXPORTS)
#define VPARE_PARSER_EXPORTS
#endif
#include "vpare_parser.h"
#include "miniz_inflate.hpp"

#include <algorithm>
#include <array>
#include <cctype>
#include <cerrno>
#include <climits>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <limits>
#include <map>
#include <optional>
#include <set>
#include <sstream>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#endif

namespace vpare {

static inline bool parse_bounded_int(std::string_view sv, int min_val, int max_val, int& out) {
    if (sv.empty() || sv.size() > 18) return false;
    for (char c : sv) {
        if (!std::isdigit(static_cast<unsigned char>(c))) return false;
    }
    char buf[24];
    std::memcpy(buf, sv.data(), sv.size());
    buf[sv.size()] = '\0';
    errno = 0;
    char* endp = nullptr;
    long long v = std::strtoll(buf, &endp, 10);
    if (errno == ERANGE || !endp || *endp != '\0') return false;
    if (v < static_cast<long long>(min_val) || v > static_cast<long long>(max_val)) return false;
    out = static_cast<int>(v);
    return true;
}

static inline bool parse_bounded_size(std::string_view sv, size_t max_val, size_t& out) {
    if (sv.empty() || sv.size() > 20) return false;
    for (char c : sv) {
        if (!std::isdigit(static_cast<unsigned char>(c))) return false;
    }
    char buf[24];
    std::memcpy(buf, sv.data(), sv.size());
    buf[sv.size()] = '\0';
    errno = 0;
    char* endp = nullptr;
    unsigned long long v = std::strtoull(buf, &endp, 10);
    if (errno == ERANGE || !endp || *endp != '\0') return false;
    if (v > static_cast<unsigned long long>(max_val)) return false;
    out = static_cast<size_t>(v);
    return true;
}

static inline bool finite_less(float a, float b) {
    const bool fa = std::isfinite(a);
    const bool fb = std::isfinite(b);
    if (!fa && !fb) return false;
    if (!fa) return false;
    if (!fb) return true;
    return a < b;
}

// ============================================================================
// UTF-8 & String Helpers (full Cyrillic support, zero external deps)
// ============================================================================

struct Utf8Char {
    uint32_t cp = 0;
    size_t len = 0;
};

static inline Utf8Char decode_utf8(std::string_view s, size_t pos) {
    if (pos >= s.size()) return {0, 0};
    uint8_t c0 = static_cast<uint8_t>(s[pos]);
    if (c0 < 0x80) return {c0, 1};
    if ((c0 & 0xE0) == 0xC0 && pos + 1 < s.size()) {
        uint8_t c1 = static_cast<uint8_t>(s[pos + 1]);
        return {static_cast<uint32_t>(((c0 & 0x1F) << 6) | (c1 & 0x3F)), 2};
    }
    if ((c0 & 0xF0) == 0xE0 && pos + 2 < s.size()) {
        uint8_t c1 = static_cast<uint8_t>(s[pos + 1]);
        uint8_t c2 = static_cast<uint8_t>(s[pos + 2]);
        return {static_cast<uint32_t>(((c0 & 0x0F) << 12) | ((c1 & 0x3F) << 6) | (c2 & 0x3F)), 3};
    }
    if ((c0 & 0xF8) == 0xF0 && pos + 3 < s.size()) {
        uint8_t c1 = static_cast<uint8_t>(s[pos + 1]);
        uint8_t c2 = static_cast<uint8_t>(s[pos + 2]);
        uint8_t c3 = static_cast<uint8_t>(s[pos + 3]);
        return {static_cast<uint32_t>(((c0 & 0x07) << 18) | ((c1 & 0x3F) << 12) | ((c2 & 0x3F) << 6) | (c3 & 0x3F)), 4};
    }
    return {c0, 1};
}

static inline void append_utf8(std::string& out, uint32_t cp) {
    if (cp < 0x80) {
        out.push_back(static_cast<char>(cp));
    } else if (cp < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else if (cp < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    }
}

static inline bool is_cyrillic_upper(uint32_t cp) {
    return (cp >= 0x0410 && cp <= 0x042F) || cp == 0x0401;
}
static inline bool is_cyrillic_lower(uint32_t cp) {
    return (cp >= 0x0430 && cp <= 0x044F) || cp == 0x0451;
}
static inline bool is_cyrillic(uint32_t cp) {
    return is_cyrillic_upper(cp) || is_cyrillic_lower(cp);
}

static std::string utf8_lower(std::string_view s) {
    std::string out;
    out.reserve(s.size());
    size_t i = 0;
    while (i < s.size()) {
        auto [cp, len] = decode_utf8(s, i);
        i += len;
        if (cp >= 'A' && cp <= 'Z') cp += 32;
        else if (cp >= 0x0410 && cp <= 0x042F) cp += 0x20;
        else if (cp == 0x0401) cp = 0x0451; // Ё -> ё
        append_utf8(out, cp);
    }
    return out;
}

static std::string clean_spaces(std::string_view s, bool keep_newlines = false) {
    std::string out;
    out.reserve(s.size());
    bool prev_space = true;
    size_t i = 0;
    while (i < s.size()) {
        auto [cp, len] = decode_utf8(s, i);
        i += len;
        if (cp == 0x00A0 || cp == '\t' || cp == '\r') cp = ' ';
        if (cp == '\n') {
            if (keep_newlines) {
                while (!out.empty() && out.back() == ' ') out.pop_back();
                if (!out.empty() && out.back() != '\n') out.push_back('\n');
                prev_space = true;
            } else {
                if (!prev_space) { out.push_back(' '); prev_space = true; }
            }
            continue;
        }
        if (cp == ' ') {
            if (!prev_space) { out.push_back(' '); prev_space = true; }
            continue;
        }
        // Normalize fancy dashes to ASCII '-'
        if (cp == 0x2013 || cp == 0x2014 || cp == 0x2212) cp = '-';
        append_utf8(out, cp);
        prev_space = false;
    }
    while (!out.empty() && (out.back() == ' ' || out.back() == '\n')) out.pop_back();
    return out;
}

static std::string trim_punct(std::string s) {
    auto is_trim = [](char c) {
        return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '.' || c == ',' || c == ';' || c == ':' || c == '-';
    };
    while (!s.empty() && is_trim(s.front())) s.erase(s.begin());
    while (!s.empty() && is_trim(s.back())) s.pop_back();
    return s;
}

static bool contains_ci(std::string_view hay_lower, std::string_view needle_lower) {
    return hay_lower.find(needle_lower) != std::string_view::npos;
}

static std::string xml_unescape(std::string_view s) {
    if (s.find('&') == std::string_view::npos) return std::string(s);
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size();) {
        if (s[i] == '&') {
            size_t semi = s.find(';', i + 1);
            if (semi != std::string_view::npos && semi - i <= 10) {
                auto ent = s.substr(i + 1, semi - i - 1);
                if (ent == "amp") { out.push_back('&'); i = semi + 1; continue; }
                if (ent == "lt") { out.push_back('<'); i = semi + 1; continue; }
                if (ent == "gt") { out.push_back('>'); i = semi + 1; continue; }
                if (ent == "quot") { out.push_back('"'); i = semi + 1; continue; }
                if (ent == "apos") { out.push_back('\''); i = semi + 1; continue; }
                if (ent.size() >= 2 && ent[0] == '#') {
                    uint32_t cp = 0;
                    bool ok = false;
                    if (ent[1] == 'x' || ent[1] == 'X') {
                        std::string_view hex = ent.substr(2);
                        bool valid_hex = !hex.empty() && hex.size() <= 8;
                        for (char ch : hex) {
                            if (!std::isxdigit(static_cast<unsigned char>(ch))) { valid_hex = false; break; }
                        }
                        if (valid_hex) {
                            char hbuf[16];
                            std::memcpy(hbuf, hex.data(), hex.size());
                            hbuf[hex.size()] = '\0';
                            errno = 0;
                            char* endp = nullptr;
                            unsigned long long v = std::strtoull(hbuf, &endp, 16);
                            if (errno == 0 && endp && *endp == '\0' && v > 0 && v <= 0x10FFFFull) {
                                cp = static_cast<uint32_t>(v);
                                ok = true;
                            }
                        }
                    } else {
                        size_t dec_val = 0;
                        if (parse_bounded_size(ent.substr(1), 0x10FFFFu, dec_val) && dec_val > 0) {
                            cp = static_cast<uint32_t>(dec_val);
                            ok = true;
                        }
                    }
                    if (ok) {
                        append_utf8(out, cp);
                        i = semi + 1;
                        continue;
                    }
                }
            }
        }
        out.push_back(s[i++]);
    }
    return out;
}

static void json_escape_append(std::string& out, std::string_view s) {
    out.push_back('"');
    for (unsigned char c : s) {
        switch (c) {
            case '"':  out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b";  break;
            case '\f': out += "\\f";  break;
            case '\n': out += "\\n";  break;
            case '\r': out += "\\r";  break;
            case '\t': out += "\\t";  break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", c);
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    out.push_back('"');
}

// ============================================================================
// Streaming XLSX Reader (handles 150k+ trailing empty rows in O(non_empty))
// ============================================================================

struct MergeRange {
    int r1 = 0, c1 = 0, r2 = 0, c2 = 0;
};

struct SheetTable {
    std::string name;
    // row (1-based) -> col (1-based) -> text
    std::map<int, std::map<int, std::string>> cells;
    std::vector<MergeRange> merges;
    int max_row = 0;
    int max_col = 0;

    std::string get(int r, int c) const {
        auto rit = cells.find(r);
        if (rit == cells.end()) return {};
        auto cit = rit->second.find(c);
        if (cit == rit->second.end()) return {};
        return cit->second;
    }

    static constexpr size_t MAX_EXPANDED_MERGE_CELLS_PER_SHEET = 50000u;

    void expand_merges() {
        size_t total_expanded = 0;
        for (const auto& m : merges) {
            if (total_expanded >= MAX_EXPANDED_MERGE_CELLS_PER_SHEET) break;
            // Protect against malformed or pathological full-sheet merges
            if (m.r1 < 1 || m.c1 < 1 || m.r2 < m.r1 || m.c2 < m.c1) continue;
            if (m.r2 - m.r1 > 40 || m.c2 - m.c1 > 40) continue;
            std::string val = get(m.r1, m.c1);
            if (val.empty()) continue;
            bool hit_cap = false;
            for (int r = m.r1; r <= m.r2 && !hit_cap; ++r) {
                auto& row_map = cells[r];
                for (int c = m.c1; c <= m.c2; ++c) {
                    if (total_expanded >= MAX_EXPANDED_MERGE_CELLS_PER_SHEET) {
                        hit_cap = true;
                        break;
                    }
                    auto it = row_map.find(c);
                    if (it == row_map.end() || it->second.empty()) {
                        row_map[c] = val;
                        ++total_expanded;
                    }
                }
                if (r > max_row) max_row = r;
            }
            if (!hit_cap && m.c2 > max_col) max_col = m.c2;
        }
    }
};

static bool parse_cell_ref(std::string_view ref, int& out_row, int& out_col) {
    // Excel limits: max 16,384 columns (XFD) and 1,048,576 rows.
    int64_t col = 0;
    size_t i = 0;
    while (i < ref.size() && ref[i] >= 'A' && ref[i] <= 'Z') {
        if (col > 16384) return false;
        col = col * 26 + (ref[i] - 'A' + 1);
        ++i;
    }
    if (col <= 0 || col > 16384 || i >= ref.size()) return false;
    int64_t row = 0;
    while (i < ref.size() && ref[i] >= '0' && ref[i] <= '9') {
        if (row > 1048576) return false;
        row = row * 10 + (ref[i] - '0');
        ++i;
    }
    if (row <= 0 || row > 1048576 || i != ref.size()) return false;
    out_row = static_cast<int>(row);
    out_col = static_cast<int>(col);
    return true;
}

static std::string_view xml_attr(std::string_view tag, std::string_view attr_name) {
    size_t pos = 0;
    while (pos < tag.size()) {
        size_t idx = tag.find(attr_name, pos);
        if (idx == std::string_view::npos) return {};
        // Ensure word boundary before attribute name
        if (idx > 0 && (std::isalnum(static_cast<unsigned char>(tag[idx - 1])) || tag[idx - 1] == '_' || tag[idx - 1] == ':')) {
            pos = idx + attr_name.size();
            continue;
        }
        size_t after = idx + attr_name.size();
        while (after < tag.size() && tag[after] == ' ') ++after;
        if (after >= tag.size() || tag[after] != '=') { pos = after; continue; }
        ++after;
        while (after < tag.size() && tag[after] == ' ') ++after;
        if (after >= tag.size() || (tag[after] != '"' && tag[after] != '\'')) { pos = after; continue; }
        char quote = tag[after++];
        size_t endq = tag.find(quote, after);
        if (endq == std::string_view::npos) return {};
        return tag.substr(after, endq - after);
    }
    return {};
}

static std::vector<std::string> parse_shared_strings(std::string_view xml) {
    std::vector<std::string> strings;
    size_t pos = 0;
    while (true) {
        size_t si_start = xml.find("<si", pos);
        if (si_start == std::string_view::npos) break;
        size_t si_gt = xml.find('>', si_start);
        if (si_gt == std::string_view::npos) break;
        if (xml[si_gt - 1] == '/') {
            strings.emplace_back();
            pos = si_gt + 1;
            continue;
        }
        size_t si_end = xml.find("</si>", si_gt + 1);
        if (si_end == std::string_view::npos) break;
        std::string_view block = xml.substr(si_gt + 1, si_end - (si_gt + 1));

        std::string acc;
        size_t tp = 0;
        while (true) {
            size_t t_open = block.find("<t", tp);
            if (t_open == std::string_view::npos) break;
            if (t_open + 2 < block.size() && block[t_open + 2] != '>' && block[t_open + 2] != ' ') {
                tp = t_open + 2;
                continue;
            }
            size_t t_gt = block.find('>', t_open + 2);
            if (t_gt == std::string_view::npos) break;
            if (block[t_gt - 1] == '/') { tp = t_gt + 1; continue; }
            size_t t_close = block.find("</t>", t_gt + 1);
            if (t_close == std::string_view::npos) break;
            acc += xml_unescape(block.substr(t_gt + 1, t_close - (t_gt + 1)));
            tp = t_close + 4;
        }
        strings.push_back(std::move(acc));
        pos = si_end + 5;
    }
    return strings;
}

static SheetTable parse_worksheet_xml(std::string_view xml, const std::vector<std::string>& shared, const std::string& name) {
    SheetTable tbl;
    tbl.name = name;

    // 1. Parse cells inside <sheetData>...</sheetData>
    size_t sd_start = xml.find("<sheetData");
    size_t sd_end = sd_start != std::string_view::npos ? xml.find("</sheetData>", sd_start) : std::string_view::npos;
    if (sd_start != std::string_view::npos && sd_end != std::string_view::npos) {
        size_t pos = sd_start;
        while (pos < sd_end) {
            size_t c_start = xml.find("<c ", pos);
            if (c_start == std::string_view::npos || c_start >= sd_end) break;
            size_t c_gt = xml.find('>', c_start);
            if (c_gt == std::string_view::npos || c_gt >= sd_end) break;

            // Self-closing empty cell <c r="A1" s="5"/> -> skip immediately!
            if (xml[c_gt - 1] == '/') {
                pos = c_gt + 1;
                continue;
            }
            size_t c_end = xml.find("</c>", c_gt + 1);
            if (c_end == std::string_view::npos || c_end > sd_end) break;

            std::string_view open_tag = xml.substr(c_start, c_gt - c_start + 1);
            std::string_view body = xml.substr(c_gt + 1, c_end - (c_gt + 1));
            pos = c_end + 4;

            auto ref = xml_attr(open_tag, "r");
            if (ref.empty()) continue;
            int r = 0, col = 0;
            if (!parse_cell_ref(ref, r, col)) continue;

            auto type_attr = xml_attr(open_tag, "t");
            std::string val;
            if (type_attr == "inlineStr") {
                size_t tp = 0;
                while (true) {
                    size_t to = body.find("<t", tp);
                    if (to == std::string_view::npos) break;
                    size_t tgt = body.find('>', to);
                    if (tgt == std::string_view::npos) break;
                    if (body[tgt - 1] == '/') { tp = tgt + 1; continue; }
                    size_t tc = body.find("</t>", tgt + 1);
                    if (tc == std::string_view::npos) break;
                    val += xml_unescape(body.substr(tgt + 1, tc - (tgt + 1)));
                    tp = tc + 4;
                }
            } else {
                size_t vo = body.find("<v>");
                if (vo == std::string_view::npos) {
                    vo = body.find("<v ");
                    if (vo != std::string_view::npos) vo = body.find('>', vo);
                    if (vo != std::string_view::npos) vo += 1;
                } else {
                    vo += 3;
                }
                if (vo != std::string_view::npos) {
                    size_t vc = body.find("</v>", vo);
                    if (vc != std::string_view::npos) {
                        std::string_view raw_v = body.substr(vo, vc - vo);
                        if (type_attr == "s") {
                            size_t idx = 0;
                            if (!shared.empty() && parse_bounded_size(raw_v, shared.size() - 1, idx)) {
                                val = shared[idx];
                            }
                        } else {
                            val = xml_unescape(raw_v);
                        }
                    }
                }
            }

            std::string cleaned = clean_spaces(val, true);
            if (!cleaned.empty()) {
                tbl.cells[r][col] = std::move(cleaned);
                if (r > tbl.max_row) tbl.max_row = r;
                if (col > tbl.max_col) tbl.max_col = col;
            }
        }
    }

    // 2. Parse <mergeCells>
    size_t mc_start = xml.find("<mergeCells");
    if (mc_start != std::string_view::npos) {
        size_t mc_end = xml.find("</mergeCells>", mc_start);
        if (mc_end == std::string_view::npos) mc_end = xml.size();
        size_t pos = mc_start;
        while (pos < mc_end) {
            size_t m = xml.find("<mergeCell", pos);
            if (m == std::string_view::npos || m >= mc_end) break;
            size_t gt = xml.find('>', m);
            if (gt == std::string_view::npos) break;
            auto ref = xml_attr(xml.substr(m, gt - m + 1), "ref");
            size_t colon = ref.find(':');
            if (colon != std::string_view::npos) {
                int r1 = 0, c1 = 0, r2 = 0, c2 = 0;
                if (parse_cell_ref(ref.substr(0, colon), r1, c1) &&
                    parse_cell_ref(ref.substr(colon + 1), r2, c2)) {
                    tbl.merges.push_back({r1, c1, r2, c2});
                }
            }
            pos = gt + 1;
        }
    }

    tbl.expand_merges();
    return tbl;
}

static bool load_xlsx_sheets(const uint8_t* data, size_t size, std::vector<SheetTable>& out_sheets, std::string& out_error) {
    zip::ZipArchive archive;
    if (!archive.open(data, size)) {
        out_error = "Invalid or corrupted .xlsx ZIP archive";
        return false;
    }

    std::vector<std::string> shared;
    std::string ss_xml;
    if (archive.read_entry("xl/sharedStrings.xml", ss_xml)) {
        shared = parse_shared_strings(ss_xml);
    }

    // Map rId -> target path from xl/_rels/workbook.xml.rels
    std::unordered_map<std::string, std::string> rels;
    std::string rels_xml;
    if (archive.read_entry("xl/_rels/workbook.xml.rels", rels_xml)) {
        size_t pos = 0;
        while (true) {
            size_t r = rels_xml.find("<Relationship", pos);
            if (r == std::string::npos) break;
            size_t gt = rels_xml.find('>', r);
            if (gt == std::string::npos) break;
            std::string_view tag(rels_xml.data() + r, gt - r + 1);
            auto id = xml_attr(tag, "Id");
            auto target = xml_attr(tag, "Target");
            if (!id.empty() && !target.empty()) {
                std::string path(target);
                if (!path.empty() && path[0] == '/') path.erase(path.begin());
                if (path.rfind("xl/", 0) != 0) path = "xl/" + path;
                rels[std::string(id)] = path;
            }
            pos = gt + 1;
        }
    }

    std::vector<std::pair<std::string, std::string>> sheet_list; // (name, zip_path)
    std::string wb_xml;
    if (archive.read_entry("xl/workbook.xml", wb_xml)) {
        size_t pos = 0;
        int idx = 1;
        while (true) {
            size_t s = wb_xml.find("<sheet ", pos);
            if (s == std::string::npos) break;
            size_t gt = wb_xml.find('>', s);
            if (gt == std::string::npos) break;
            std::string_view tag(wb_xml.data() + s, gt - s + 1);
            std::string sname = xml_unescape(xml_attr(tag, "name"));
            auto rid = xml_attr(tag, "r:id");
            std::string target;
            if (!rid.empty() && rels.count(std::string(rid))) {
                target = rels[std::string(rid)];
            } else {
                target = "xl/worksheets/sheet" + std::to_string(idx) + ".xml";
            }
            if (archive.has(target)) {
                sheet_list.push_back({sname.empty() ? ("Sheet" + std::to_string(idx)) : sname, target});
            }
            ++idx;
            pos = gt + 1;
        }
    }

    if (sheet_list.empty()) {
        auto names = archive.list_names();
        std::sort(names.begin(), names.end());
        for (const auto& n : names) {
            if (n.rfind("xl/worksheets/sheet", 0) == 0 && n.ends_with(".xml")) {
                sheet_list.push_back({n, n});
            }
        }
    }

    if (sheet_list.empty()) {
        out_error = "No worksheets found inside .xlsx archive";
        return false;
    }

    for (const auto& [sname, path] : sheet_list) {
        std::string xml;
        if (!archive.read_entry(path, xml)) continue;
        SheetTable tbl = parse_worksheet_xml(xml, shared, sname);
        if (!tbl.cells.empty()) {
            out_sheets.push_back(std::move(tbl));
        }
    }

    if (out_sheets.empty()) {
        out_error = "Worksheets contain no readable cells";
        return false;
    }
    return true;
}

// ============================================================================
// Domain Extraction Helpers (KFU Groups, Dates, Times, Teachers, Rooms)
// ============================================================================

struct AcademicContext {
    int start_year = 2026;
    int end_year = 2027;
    int semester_num = 1; // 1 = autumn/winter, 2 = spring/summer
    std::string academic_year = "2026/2027";
    std::string semester_label = "1 семестр 2026/2027";
};

static AcademicContext detect_academic_context(const std::string& filename, const std::vector<SheetTable>& sheets) {
    AcademicContext ctx;
    std::string probe = filename + " ";
    for (const auto& sh : sheets) {
        probe += sh.name + " ";
        int checked = 0;
        for (const auto& [r, cols] : sh.cells) {
            if (r > 18 || checked > 60) break;
            for (const auto& [c, v] : cols) {
                probe += v + " ";
                if (++checked > 60) break;
            }
        }
    }

    // Find 202X[-_/]202Y or 202X[-_/]2Y
    for (size_t i = 0; i + 6 < probe.size(); ++i) {
        if (probe[i] == '2' && probe[i + 1] == '0' && std::isdigit(static_cast<unsigned char>(probe[i + 2])) && std::isdigit(static_cast<unsigned char>(probe[i + 3]))) {
            int y1 = 0;
            if (!parse_bounded_int(std::string_view(probe).substr(i, 4), 2020, 2035, y1)) continue;
            if (i + 5 < probe.size() && (probe[i + 4] == '/' || probe[i + 4] == '-' || probe[i + 4] == '_')) {
                if (i + 8 < probe.size() && probe[i + 5] == '2' && probe[i + 6] == '0' &&
                    std::isdigit(static_cast<unsigned char>(probe[i + 7])) && std::isdigit(static_cast<unsigned char>(probe[i + 8]))) {
                    int y2 = 0;
                    if (parse_bounded_int(std::string_view(probe).substr(i + 5, 4), 2021, 2036, y2) && y2 == y1 + 1) {
                        ctx.start_year = y1;
                        ctx.end_year = y2;
                        break;
                    }
                } else if (i + 6 < probe.size() && std::isdigit(static_cast<unsigned char>(probe[i + 5])) && std::isdigit(static_cast<unsigned char>(probe[i + 6]))) {
                    int y2_short = 0;
                    if (parse_bounded_int(std::string_view(probe).substr(i + 5, 2), 21, 36, y2_short)) {
                        int y2 = 2000 + y2_short;
                        if (y2 == y1 + 1) {
                            ctx.start_year = y1;
                            ctx.end_year = y2;
                            break;
                        }
                    }
                }
            }
        }
    }

    std::string low = utf8_lower(probe);
    if (contains_ci(low, "2 сем") || contains_ci(low, "2_сем") || contains_ci(low, "2.sem") ||
        contains_ci(low, "2_sem") || contains_ci(low, "весен") || contains_ci(low, "летн")) {
        ctx.semester_num = 2;
    } else {
        ctx.semester_num = 1;
    }

    ctx.academic_year = std::to_string(ctx.start_year) + "/" + std::to_string(ctx.end_year);
    ctx.semester_label = std::to_string(ctx.semester_num) + " семестр " + ctx.academic_year;
    return ctx;
}

// Detect KFU group token like "09-562", "09-562 (1)", "06-411", "01-311А", "01.2-401", "07-301"
static bool is_kfu_group_header(const std::string& raw, std::string& out_group_clean) {
    std::string s = clean_spaces(raw);
    if (s.size() < 5 || s.size() > 140) return false;
    // Reject obvious non-group strings
    std::string low = utf8_lower(s);
    if (contains_ci(low, "дата") || contains_ci(low, "время") || contains_ci(low, "день") ||
        contains_ci(low, "курс") || contains_ci(low, "ауд.") || contains_ci(low, "утверждаю") ||
        contains_ci(low, "согласовано") || contains_ci(low, "консультация")) {
        return false;
    }

    // Check pattern DD-DDD or DD.D-DDD at start
    size_t i = 0;
    if (s.size() >= 6 && std::isdigit(static_cast<unsigned char>(s[0])) && std::isdigit(static_cast<unsigned char>(s[1]))) {
        i = 2;
        if (i + 1 < s.size() && s[i] == '.' && std::isdigit(static_cast<unsigned char>(s[i + 1]))) i += 2;
        if (i < s.size() && s[i] == '-') {
            ++i;
            int digits = 0;
            while (i < s.size() && std::isdigit(static_cast<unsigned char>(s[i]))) { ++i; ++digits; }
            if (digits >= 3 && digits <= 4) {
                // Optional letter suffix (e.g., 01-441А or 06-301а)
                if (i < s.size()) {
                    auto [cp, l] = decode_utf8(s, i);
                    if (is_cyrillic(cp) || (cp >= 'A' && cp <= 'Z') || (cp >= 'a' && cp <= 'z')) {
                        i += l;
                    }
                }
                std::string base = s.substr(0, i);
                // Check for explicit subgroup "(1)" / "(2)" / "(3)"
                std::string rest = clean_spaces(s.substr(i));
                if (rest.size() >= 3 && rest[0] == '(' && std::isdigit(static_cast<unsigned char>(rest[1])) && rest[2] == ')') {
                    out_group_clean = base + " (" + rest[1] + ")";
                } else {
                    out_group_clean = base;
                }
                return true;
            }
        }
    }
    return false;
}

static std::string extract_first_group_in_text(const std::string& text) {
    for (size_t i = 0; i + 5 < text.size(); ++i) {
        if (i > 0 && std::isdigit(static_cast<unsigned char>(text[i - 1]))) continue;
        if (std::isdigit(static_cast<unsigned char>(text[i])) && std::isdigit(static_cast<unsigned char>(text[i + 1]))) {
            size_t j = i + 2;
            if (j + 1 < text.size() && text[j] == '.' && std::isdigit(static_cast<unsigned char>(text[j + 1]))) j += 2;
            if (j < text.size() && text[j] == '-') {
                ++j;
                int digits = 0;
                while (j < text.size() && std::isdigit(static_cast<unsigned char>(text[j]))) { ++j; ++digits; }
                if (digits == 3 || digits == 4) {
                    if (j < text.size()) {
                        auto [cp, l] = decode_utf8(text, j);
                        if (is_cyrillic(cp)) j += l;
                    }
                    // Optional "-1" / "-2" subgroup suffix (e.g., "01.2-617-1")
                    if (j + 1 < text.size() && text[j] == '-' && std::isdigit(static_cast<unsigned char>(text[j + 1]))) {
                        j += 2;
                    }
                    std::string base = text.substr(i, j - i);
                    // Check trailing (1)/(2)
                    size_t k = j;
                    while (k < text.size() && text[k] == ' ') ++k;
                    if (k + 2 < text.size() && text[k] == '(' && (text[k + 1] == '1' || text[k + 1] == '2') && text[k + 2] == ')') {
                        return base + " (" + text[k + 1] + ")";
                    }
                    return base;
                }
            }
        }
    }
    return {};
}

static int parse_russian_month(const std::string& low) {
    static const std::pair<const char*, int> MONTHS[] = {
        {"январ", 1}, {"феврал", 2}, {"март", 3}, {"апрел", 4},
        {"мая", 5}, {"май", 5}, {"июн", 6}, {"июл", 7},
        {"август", 8}, {"сентябр", 9}, {"октябр", 10}, {"ноябр", 11}, {"декабр", 12}
    };
    for (const auto& [stem, num] : MONTHS) {
        if (contains_ci(low, stem)) return num;
    }
    return 0;
}

static int parse_weekday_index(const std::string& low) {
    if (contains_ci(low, "понедельник") || low == "пн") return 1;
    if (contains_ci(low, "вторник") || low == "вт") return 2;
    if (contains_ci(low, "среда") || contains_ci(low, "среду") || low == "ср") return 3;
    if (contains_ci(low, "четверг") || low == "чт") return 4;
    if (contains_ci(low, "пятниц") || low == "пт") return 5;
    if (contains_ci(low, "суббот") || low == "сб") return 6;
    if (contains_ci(low, "воскресен") || low == "вс") return 7;
    return 0;
}

static std::string weekday_name_ru(int idx) {
    static const char* NAMES[] = {"", "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"};
    return (idx >= 1 && idx <= 7) ? NAMES[idx] : "";
}

struct ParsedDate {
    std::string iso;   // YYYY-MM-DD
    std::string label; // Original readable label
    bool valid = false;
    bool has_explicit_marker = false; // Explicit year, Russian month name, or weekday
};

static bool is_followed_by_time_range_rhs(const std::string& s, size_t pos) {
    size_t k = pos;
    while (k < s.size() && s[k] == ' ') ++k;
    if (k >= s.size() || s[k] != '-') return false;
    ++k;
    while (k < s.size() && s[k] == ' ') ++k;
    size_t hs = k;
    int h2 = 0;
    while (k < s.size() && std::isdigit(static_cast<unsigned char>(s[k])) && k - hs < 2) {
        h2 = h2 * 10 + (s[k++] - '0');
    }
    if (k == hs || k >= s.size() || (s[k] != ':' && s[k] != '.')) return false;
    ++k;
    if (k + 1 >= s.size() || !std::isdigit(static_cast<unsigned char>(s[k])) || !std::isdigit(static_cast<unsigned char>(s[k + 1]))) return false;
    int m2 = (s[k] - '0') * 10 + (s[k + 1] - '0');
    return h2 >= 7 && h2 <= 23 && m2 >= 0 && m2 <= 59;
}

static ParsedDate parse_date_string(const std::string& raw, const AcademicContext& ctx, bool require_explicit = false) {
    std::string s = clean_spaces(raw);
    if (s.empty()) return {};
    std::string low = utf8_lower(s);
    const bool has_weekday = parse_weekday_index(low) > 0;

    // 1. DD.MM.YYYY or DD.MM.YY or DD.MM
    for (size_t i = 0; i + 4 <= s.size(); ++i) {
        if (!std::isdigit(static_cast<unsigned char>(s[i]))) continue;
        // Left boundary: never start mid-number or mid-dotted-code (e.g. FGOS "03.05.01" -> "05.01")
        if (i > 0) {
            unsigned char prev = static_cast<unsigned char>(s[i - 1]);
            if (std::isdigit(prev) || prev == '.' || prev == '/' || prev == ':') continue;
        }

        int d = 0, m = 0, y = 0;
        size_t j = i;
        while (j < s.size() && std::isdigit(static_cast<unsigned char>(s[j])) && j - i < 2) {
            d = d * 10 + (s[j++] - '0');
        }
        if (j >= s.size() || (s[j] != '.' && s[j] != '/')) continue;
        char sep = s[j++];
        size_t ms = j;
        while (j < s.size() && std::isdigit(static_cast<unsigned char>(s[j])) && j - ms < 2) {
            m = m * 10 + (s[j++] - '0');
        }
        if (j == ms || (j < s.size() && std::isdigit(static_cast<unsigned char>(s[j])))) continue;
        // Reject if followed by ':' (cannot be a date)
        if (j < s.size() && s[j] == ':') continue;

        bool has_year = false;
        if (j + 1 < s.size() && (s[j] == '.' || s[j] == '/') && std::isdigit(static_cast<unsigned char>(s[j + 1]))) {
            has_year = true;
            ++j;
            size_t ys = j;
            while (j < s.size() && std::isdigit(static_cast<unsigned char>(s[j])) && j - ys < 4) {
                y = y * 10 + (s[j++] - '0');
            }
            size_t ylen = j - ys;
            if (j < s.size() && (std::isdigit(static_cast<unsigned char>(s[j])) || s[j] == '.' || s[j] == '/')) {
                continue;
            }
            if (ylen == 2) y += 2000;
            else if (ylen != 4) continue;
        }

        if (!has_year) {
            // Never mistake a time range like "10.10-11.40" or "08.30 - 10.00" for a DD.MM date.
            if (is_followed_by_time_range_rhs(s, j)) continue;
            if (require_explicit && !has_weekday) continue;
            // Distinguish KFU bell-slot times like "10.10", "12.10", "14.10" from October dates when
            // no year or weekday context is present: October (m == 10) is never a regular session month,
            // whereas :10 is the standard KFU bell minute (2nd/3rd/4th/5th/6th slots).
            if (sep == '.' && !has_weekday && d >= 8 && d <= 21 && m == 10) continue;
        }

        if (d >= 1 && d <= 31 && m >= 1 && m <= 12) {
            if (!has_year) y = (m >= 9) ? ctx.start_year : ctx.end_year;
            if (y >= 2020 && y <= 2035) {
                char buf[16];
                std::snprintf(buf, sizeof(buf), "%04d-%02d-%02d", y, m, d);
                return {buf, s, true, has_year || has_weekday};
            }
        }
    }

    // 2. "8 января (пятница)" or "23 мая"
    int month = parse_russian_month(low);
    if (month > 0) {
        int day = 0;
        for (size_t i = 0; i < s.size(); ++i) {
            if (std::isdigit(static_cast<unsigned char>(s[i]))) {
                size_t ds = i;
                while (i < s.size() && std::isdigit(static_cast<unsigned char>(s[i]))) ++i;
                int v = 0;
                if (parse_bounded_int(std::string_view(s).substr(ds, i - ds), 1, 31, v)) {
                    day = v;
                    break;
                }
            }
        }
        if (day > 0) {
            int year = (month >= 9) ? ctx.start_year : ctx.end_year;
            char buf[16];
            std::snprintf(buf, sizeof(buf), "%04d-%02d-%02d", year, month, day);
            return {buf, s, true, true};
        }
    }

    return {};
}

struct ParsedTime {
    std::string start; // HH:MM
    std::string end;   // HH:MM or ""
    std::string display;
    size_t match_start = std::string::npos;
    size_t match_end = std::string::npos;
    bool valid = false;
};

static ParsedTime parse_time_range(const std::string& text) {
    auto fmt = [](int h, int m) -> std::string {
        char buf[8];
        std::snprintf(buf, sizeof(buf), "%02d:%02d", h, m);
        return buf;
    };

    for (size_t i = 0; i + 3 < text.size(); ++i) {
        if (i > 0 && (std::isdigit(static_cast<unsigned char>(text[i - 1])) || text[i - 1] == '.' || text[i - 1] == '/')) continue;
        // Skip date patterns like 23.05.2026 or code 09.03.02
        if (!std::isdigit(static_cast<unsigned char>(text[i]))) continue;
        size_t j = i;
        int h1 = 0;
        while (j < text.size() && std::isdigit(static_cast<unsigned char>(text[j])) && j - i < 2) {
            h1 = h1 * 10 + (text[j++] - '0');
        }
        if (j >= text.size() || (text[j] != ':' && text[j] != '.')) continue;
        char sep = text[j++];
        if (j + 1 >= text.size() || !std::isdigit(static_cast<unsigned char>(text[j])) || !std::isdigit(static_cast<unsigned char>(text[j + 1]))) continue;
        int m1 = (text[j] - '0') * 10 + (text[j + 1] - '0');
        j += 2;
        // Reject if followed by digit ("12.20" inside "17.12.2026"), or '.'/'/' followed by optional spaces + digit ("11.01. 2027", "09.03.02")
        // Allow trailing sentence period before non-digit text like "12.10. ауд. 1113".
        if (j < text.size() && std::isdigit(static_cast<unsigned char>(text[j]))) continue;
        if (j < text.size() && (text[j] == '.' || text[j] == '/')) {
            size_t p = j + 1;
            while (p < text.size() && text[p] == ' ') ++p;
            if (p < text.size() && std::isdigit(static_cast<unsigned char>(text[p]))) continue;
        }
        if (h1 < 7 || h1 > 22 || m1 < 0 || m1 > 59) continue;

        size_t end_pos = j;
        std::string t1 = fmt(h1, m1);
        std::string t2;

        // Optional "- HH:MM" / "- HH.MM"
        size_t k = j;
        while (k < text.size() && text[k] == ' ') ++k;
        if (k < text.size() && text[k] == '-') {
            ++k;
            while (k < text.size() && text[k] == ' ') ++k;
            size_t h2s = k;
            int h2 = 0;
            while (k < text.size() && std::isdigit(static_cast<unsigned char>(text[k])) && k - h2s < 2) {
                h2 = h2 * 10 + (text[k++] - '0');
            }
            if (k < text.size() && (text[k] == ':' || text[k] == '.' || text[k] == sep)) {
                ++k;
                if (k + 1 < text.size() && std::isdigit(static_cast<unsigned char>(text[k])) && std::isdigit(static_cast<unsigned char>(text[k + 1]))) {
                    int m2 = (text[k] - '0') * 10 + (text[k + 1] - '0');
                    k += 2;
                    if (h2 >= 7 && h2 <= 23 && m2 >= 0 && m2 <= 59) {
                        t2 = fmt(h2, m2);
                        end_pos = k;
                    }
                }
            }
        }

        // Expand match around optional parentheses like "(9.00)"
        size_t mstart = i;
        if (mstart > 0 && text[mstart - 1] == '(' && end_pos < text.size() && text[end_pos] == ')') {
            --mstart;
            ++end_pos;
        }
        return {t1, t2, t2.empty() ? t1 : (t1 + "-" + t2), mstart, end_pos, true};
    }
    return {};
}

// Extract teacher "Фамилия И.О." (first match + span)
struct TeacherMatch {
    std::string name;
    size_t start = std::string::npos;
    size_t end = std::string::npos;
};

static TeacherMatch extract_teacher(const std::string& text) {
    size_t i = 0;
    while (i < text.size()) {
        auto [cp, len] = decode_utf8(text, i);
        if (is_cyrillic_upper(cp)) {
            size_t word_start = i;
            size_t j = i + len;
            int lower_cnt = 0;
            while (j < text.size()) {
                auto [c2, l2] = decode_utf8(text, j);
                if (is_cyrillic_lower(c2) || c2 == '-') {
                    if (is_cyrillic_lower(c2)) ++lower_cnt;
                    j += l2;
                } else if (c2 == '-' && j + l2 < text.size()) {
                    j += l2;
                } else {
                    break;
                }
            }
            if (lower_cnt >= 2) {
                size_t k = j;
                while (k < text.size() && text[k] == ' ') ++k;
                // Expect Initial1 '.' [space] [Initial2 '.']
                auto [i1, l1] = decode_utf8(text, k);
                if (is_cyrillic_upper(i1) && k + l1 < text.size() && text[k + l1] == '.') {
                    size_t end_pos = k + l1 + 1;
                    size_t k2 = end_pos;
                    while (k2 < text.size() && text[k2] == ' ') ++k2;
                    auto [i2, l2] = decode_utf8(text, k2);
                    if (is_cyrillic_upper(i2)) {
                        size_t after_i2 = k2 + l2;
                        if (after_i2 < text.size() && text[after_i2] == '.') {
                            end_pos = after_i2 + 1;
                        } else if (after_i2 >= text.size() || text[after_i2] == ',' || text[after_i2] == ' ' || text[after_i2] == ';' || text[after_i2] == '(' || text[after_i2] == '-') {
                            end_pos = after_i2;
                            std::string found = clean_spaces(text.substr(word_start, end_pos - word_start)) + ".";
                            return {found, word_start, end_pos};
                        }
                    }
                    std::string found = clean_spaces(text.substr(word_start, end_pos - word_start));
                    return {found, word_start, end_pos};
                }
            }
        }
        i += len;
    }
    return {};
}

struct LocationInfo {
    std::string room;
    std::string building;
    bool is_distance = false;
    size_t cut_pos = std::string::npos;
};

static LocationInfo extract_location(const std::string& text) {
    LocationInfo loc;
    std::string low = utf8_lower(text);

    if (contains_ci(low, "дистанц") || contains_ci(low, "по ссылке") || contains_ci(low, "teams") || contains_ci(low, "онлайн")) {
        loc.is_distance = true;
        for (const char* kw : {"- дистанц", "дистанц", "по ссылке"}) {
            size_t p = low.find(kw);
            if (p != std::string::npos) {
                loc.cut_pos = std::min(loc.cut_pos, p);
            }
        }
    }

    // Check building keywords (slice right after "кремл" so week numbers like "10-18 нед." never spoof building 18)
    size_t kr_pos = low.find("кремл");
    if (kr_pos == std::string::npos) kr_pos = low.find("крем.");
    if (kr_pos == std::string::npos) kr_pos = low.find("кемл.");
    if (kr_pos != std::string::npos) {
        std::string kr_window = low.substr(kr_pos, std::min<size_t>(28, low.size() - kr_pos));
        if (contains_ci(kr_window, "16а") || contains_ci(kr_window, "16 а")) loc.building = "Кремл. 16А";
        else if (contains_ci(kr_window, "35")) loc.building = "Кремл. 35";
        else if (contains_ci(kr_window, "18")) loc.building = "Кремл. 18";
        else if (contains_ci(kr_window, "16")) loc.building = "Кремл. 16А";
        else loc.building = "Кремл. 35";
    } else if (contains_ci(low, "уникс")) {
        loc.building = "УНИКС";
        loc.room = "УНИКС";
    } else if (contains_ci(low, "бустан") || contains_ci(low, "бустин") || contains_ci(low, "буста")) {
        loc.building = "СК «Бустан»";
        loc.room = "СК «Бустан»";
    } else if (contains_ci(low, "нужина")) {
        loc.building = "Нужина 2";
    } else if (contains_ci(low, "татарстан")) {
        loc.building = "Татарстан 2";
    } else if (contains_ci(low, "сайдашев")) {
        if (contains_ci(low, "корп. 3") || contains_ci(low, "корп.3") || contains_ci(low, "к.3")) loc.building = "Сайдашева 12 (к.3)";
        else loc.building = "Сайдашева 12";
    } else if (contains_ci(low, "бутлеров")) {
        loc.building = "Бутлерова 4";
    } else if (contains_ci(low, "спартаков")) {
        if (contains_ci(low, "2а") || contains_ci(low, "2 а")) loc.building = "Спартаковская 2А";
        else loc.building = "Спартаковская 2";
    } else if (contains_ci(low, "межлаук")) {
        loc.building = "Межлаука 1";
    } else if (contains_ci(low, "астрономическ")) {
        loc.building = "Астрономическая 18";
    } else if (contains_ci(low, "к.маркс") || contains_ci(low, "к. маркс") || contains_ci(low, "карла маркс") || contains_ci(low, "к.марков")) {
        if (contains_ci(low, "76")) loc.building = "К. Маркса 76 (к.2)";
        else if (contains_ci(low, "74а") || contains_ci(low, "74 а")) loc.building = "К. Маркса 74А";
        else loc.building = "К. Маркса 74";
    } else if (contains_ci(low, "волков")) {
        loc.building = "Волкова 18";
    } else if (contains_ci(low, "оренбург")) {
        loc.building = "Оренбургский тракт 10";
    } else if (contains_ci(low, "б. красн") || contains_ci(low, "б.красн") || contains_ci(low, "большая красн")) {
        loc.building = "Б. Красная 51";
    } else if (contains_ci(low, "вишневск")) {
        loc.building = "Вишневского 2а";
    } else if (contains_ci(low, "толстого")) {
        loc.building = "Толстого 5/28";
    } else if (contains_ci(low, "парижской")) {
        loc.building = "П. Коммуны 9";
    }

    // Extract "ауд. 905" / "ауд.1006" / "каб. 216" (never match "К.Маркса" as "к."!)
    for (const char* marker : {"ауд.", "ауд ", "каб."}) {
        size_t pos = low.find(marker);
        if (pos != std::string::npos) {
            loc.cut_pos = std::min(loc.cut_pos, pos);
            size_t j = pos + std::strlen(marker);
            while (j < text.size() && (text[j] == ' ' || text[j] == '.')) ++j;
            size_t rstart = j;
            while (j < text.size() && text[j] != ',' && text[j] != '(' && text[j] != ';' && text[j] != '\n') {
                auto [cp, l] = decode_utf8(text, j);
                if (cp == ' ' && j > rstart) {
                    size_t nxt = j + 1;
                    if (nxt < text.size() && (text[nxt] == '(' || text[nxt] == '-')) break;
                    if (j - rstart >= 3) break;
                }
                j += l;
            }
            std::string rm = trim_punct(clean_spaces(text.substr(rstart, j - rstart)));
            if (!rm.empty() && rm.size() <= 20) {
                loc.room = rm;
            }
            break;
        }
    }

    // Fallback for ITIS / informal room phrasing like "в 1409", "в 1509", "B 1308", "B1408"
    if (loc.room.empty() && !loc.is_distance) {
        for (size_t i = 0; i + 4 < text.size(); ++i) {
            bool is_v = false;
            size_t after_v = 0;
            // Cyrillic 'в' (0xD0 0xB2) or 'В' (0xD0 0x92), or OCR-confused Latin 'B'/'b'
            unsigned char b0 = static_cast<unsigned char>(text[i]);
            if (b0 == 0xD0 && i + 1 < text.size() &&
                (static_cast<unsigned char>(text[i + 1]) == 0xB2 || static_cast<unsigned char>(text[i + 1]) == 0x92)) {
                is_v = (i == 0 || text[i - 1] == ' ' || text[i - 1] == ',');
                after_v = i + 2;
            } else if ((text[i] == 'B' || text[i] == 'b') && (i == 0 || text[i - 1] == ' ' || text[i - 1] == ',')) {
                is_v = true;
                after_v = i + 1;
            }
            if (!is_v) continue;
            size_t j = after_v;
            while (j < text.size() && text[j] == ' ') ++j;
            // Expect a 3-4 digit room number (100..1999) not followed by ':' or '.' (not a time or year)
            size_t dstart = j;
            while (j < text.size() && std::isdigit(static_cast<unsigned char>(text[j]))) ++j;
            size_t dlen = j - dstart;
            if (dlen == 3 || dlen == 4) {
                if (j < text.size() && (text[j] == ':' || text[j] == '.')) continue;
                int num = 0;
                if (parse_bounded_int(std::string_view(text).substr(dstart, dlen), 100, 1999, num)) {
                    // Optional single Cyrillic/Latin room letter suffix like "108А"
                    size_t rend = j;
                    if (rend < text.size() && std::isalpha(static_cast<unsigned char>(text[rend]))) ++rend;
                    loc.room = text.substr(dstart, rend - dstart);
                    loc.cut_pos = std::min(loc.cut_pos, i);
                    break;
                }
            }
        }
    }

    return loc;
}

static bool is_footer_or_junk(const std::string& text) {
    std::string low = trim_punct(utf8_lower(clean_spaces(text)));
    if (low.empty()) return true;
    // Reject standalone weekday separator cells ("пн", "вт", ..., "суббота")
    if (low == "пн" || low == "вт" || low == "ср" || low == "чт" || low == "пт" || low == "сб" || low == "вс" ||
        low == "понедельник" || low == "вторник" || low == "среда" || low == "четверг" ||
        low == "пятница" || low == "суббота" || low == "воскресенье" ||
        low == "день" || low == "время" || low == "дата" || low == "день недели") {
        return true;
    }
    return contains_ci(low, "____") ||
           contains_ci(low, "утверждаю") ||
           contains_ci(low, "согласовано") ||
           contains_ci(low, "департамент образования") ||
           contains_ci(low, "учебно-методическ") ||
           contains_ci(low, "директор института") ||
           contains_ci(low, "зам. дир") ||
           contains_ci(low, "зам.дир") ||
           contains_ci(low, "зам. директора") ||
           contains_ci(low, "заместитель директора") ||
           contains_ci(low, "ответственный за расписание") ||
           contains_ci(low, "ответственный за составление") ||
           contains_ci(low, "проректор");
}

static bool looks_like_major_header_cell(const std::string& text) {
    std::string s = clean_spaces(text);
    if (s.empty()) return false;
    // Detect FGOS major code pattern like "(09.03.02)" or "01.03.02 ..." without an actual time or room
    bool has_fgos = false;
    for (size_t i = 0; i + 8 <= s.size(); ++i) {
        if (std::isdigit(static_cast<unsigned char>(s[i])) &&
            std::isdigit(static_cast<unsigned char>(s[i + 1])) &&
            s[i + 2] == '.' &&
            std::isdigit(static_cast<unsigned char>(s[i + 3])) &&
            std::isdigit(static_cast<unsigned char>(s[i + 4])) &&
            s[i + 5] == '.' &&
            std::isdigit(static_cast<unsigned char>(s[i + 6])) &&
            std::isdigit(static_cast<unsigned char>(s[i + 7]))) {
            has_fgos = true;
            break;
        }
    }
    if (!has_fgos) return false;
    auto pt = parse_time_range(s);
    auto loc = extract_location(s);
    auto tm = extract_teacher(s);
    return !pt.valid && loc.room.empty() && !loc.is_distance && tm.name.empty();
}

// ============================================================================
// Session Event Model & Cell Parser (Exams & Credits)
// ============================================================================

struct SessionEvent {
    std::string id;
    std::string kind;      // "exam" | "consultation" | "credit" | "diff_credit"
    std::string date;      // YYYY-MM-DD
    std::string date_label;
    std::string time;
    std::string time_start;
    std::string time_end;
    std::string subject;
    std::string teacher;
    std::string room;
    std::string building;
    bool is_distance = false;
    int subgroup = 0;      // 0 = none, 1, 2
    bool is_elective = false;
    std::string raw_text;
};

struct SessionGroup {
    std::string id;
    std::string group;
    std::string course;
    std::string major;
    std::vector<SessionEvent> events;
};

static std::vector<std::string> split_session_cell_segments(const std::string& raw) {
    std::vector<std::string> parts;
    std::string cur;
    for (size_t i = 0; i < raw.size(); ++i) {
        char c = raw[i];
        if (c == ';' || c == '\n') {
            std::string trimmed = clean_spaces(cur);
            if (!trimmed.empty()) parts.push_back(std::move(trimmed));
            cur.clear();
        } else {
            cur.push_back(c);
        }
    }
    std::string trimmed = clean_spaces(cur);
    if (!trimmed.empty()) parts.push_back(std::move(trimmed));
    return parts;
}

static std::vector<SessionEvent> parse_session_cell(
    const std::string& cell_text,
    const ParsedDate& pdate,
    const std::string& col_time_fallback,
    VpareImportKind import_kind
) {
    std::vector<SessionEvent> out;
    if (cell_text.empty() || is_footer_or_junk(cell_text)) return out;

    std::string whole_low = utf8_lower(cell_text);
    bool cell_is_consult = contains_ci(whole_low, "консультац");
    bool cell_is_elective = contains_ci(whole_low, "дисциплина по выбору") || contains_ci(whole_low, "по выбору");

    auto segments = split_session_cell_segments(cell_text);
    // Also handle comma-separated second elective inside one segment like "...Гиниятова Д.Х., 11.30 Вопросы..."
    std::vector<std::string> expanded;
    for (const auto& seg : segments) {
        size_t split_at = std::string::npos;
        if (cell_is_elective) {
            // Look for ", HH.MM " after offset 15
            for (size_t k = 15; k + 6 < seg.size(); ++k) {
                if (seg[k] == ',' && seg[k + 1] == ' ') {
                    auto pt = parse_time_range(seg.substr(k + 2, 14));
                    if (pt.valid && pt.match_start <= 2) {
                        split_at = k;
                        break;
                    }
                }
            }
        }
        if (split_at != std::string::npos) {
            expanded.push_back(clean_spaces(seg.substr(0, split_at)));
            expanded.push_back(clean_spaces(seg.substr(split_at + 1)));
        } else {
            expanded.push_back(seg);
        }
    }

    std::string last_subject;
    std::string last_time;
    std::string last_time_start;
    std::string last_time_end;

    for (const auto& seg : expanded) {
        if (seg.size() < 4 || is_footer_or_junk(seg)) continue;
        std::string work = seg;
        std::string low = utf8_lower(work);

        SessionEvent ev;
        ev.date = pdate.iso;
        ev.date_label = pdate.label;
        ev.raw_text = seg;
        ev.is_elective = cell_is_elective || contains_ci(low, "по выбору");

        // Subgroup detection ("1 подгруппа", "2 подгруппа", "1 п/г", "2 п/г")
        if (contains_ci(low, "1 подгруп") || contains_ci(low, "1 п/г")) {
            ev.subgroup = 1;
        } else if (contains_ci(low, "2 подгруп") || contains_ci(low, "2 п/г")) {
            ev.subgroup = 2;
        }

        // Event kind
        bool seg_consult = cell_is_consult || contains_ci(low, "консультац");
        if (seg_consult) {
            ev.kind = "consultation";
        } else if (import_kind == VPARE_IMPORT_CREDITS) {
            if (contains_ci(low, "диф") || contains_ci(low, "оценк")) ev.kind = "diff_credit";
            else ev.kind = "credit";
        } else {
            if (contains_ci(low, "диф. зач") || contains_ci(low, "диф.зач")) ev.kind = "diff_credit";
            else if (contains_ci(low, "зачет") || contains_ci(low, "зачёт")) ev.kind = "credit";
            else ev.kind = "exam";
        }

        // Time
        auto pt = parse_time_range(work);
        if (pt.valid) {
            ev.time = pt.display;
            ev.time_start = pt.start;
            ev.time_end = pt.end;
            work.erase(pt.match_start, pt.match_end - pt.match_start);
            work = clean_spaces(work);
        } else if (!col_time_fallback.empty()) {
            auto pt2 = parse_time_range(col_time_fallback);
            if (pt2.valid) {
                ev.time = pt2.display;
                ev.time_start = pt2.start;
                ev.time_end = pt2.end;
            } else {
                ev.time = col_time_fallback;
            }
        }

        // Location
        auto loc = extract_location(work);
        ev.room = loc.room;
        ev.building = loc.building;
        ev.is_distance = loc.is_distance;

        // Teacher
        auto tm = extract_teacher(work);
        ev.teacher = tm.name;

        // Subject extraction: slice up to teacher or location
        size_t cut = work.size();
        if (tm.start != std::string::npos) cut = std::min(cut, tm.start);
        if (loc.cut_pos != std::string::npos) cut = std::min(cut, loc.cut_pos);
        std::string subj = clean_spaces(work.substr(0, cut));

        // Strip leading boilerplate markers ("Консультация.", "Дисциплина по выбору:", "1 подгруппа", "2 подгруппа")
        for (int pass = 0; pass < 3; ++pass) {
            std::string sl = utf8_lower(subj);
            const char* prefixes[] = {
                "консультация.", "консультация:", "консультация",
                "дисциплина по выбору:", "дисциплины по выбору:", "дисциплина по выбору",
                "1 подгруппа", "2 подгруппа", "1 п/г", "2 п/г",
                "экзамен.", "экзамен:", "зачёт.", "зачет.", "зачёт:", "зачет:"
            };
            bool stripped = false;
            for (const char* p : prefixes) {
                size_t plen = std::strlen(p);
                if (sl.size() >= plen && sl.compare(0, plen, p) == 0) {
                    subj = trim_punct(clean_spaces(subj.substr(plen)));
                    stripped = true;
                    break;
                }
            }
            if (!stripped) break;
        }
        subj = trim_punct(subj);

        // Parallel subgroup/teacher continuation inside the same cell (e.g.
        // "Иностранный язык. 15.50, Закирова Г.Ш. ауд. 801; Ситдикова Ф.Б. ауд. 904"):
        // inherit subject and time from the preceding segment instead of using teacher+room as subject.
        if (subj.empty() && !last_subject.empty() && (!tm.name.empty() || !loc.room.empty() || loc.is_distance)) {
            subj = last_subject;
            if (!pt.valid && ev.time.empty() && !last_time.empty()) {
                ev.time = last_time;
                ev.time_start = last_time_start;
                ev.time_end = last_time_end;
            }
        } else if (!subj.empty()) {
            last_subject = subj;
            if (!ev.time.empty()) {
                last_time = ev.time;
                last_time_start = ev.time_start;
                last_time_end = ev.time_end;
            }
        }

        // Skip standalone signature cells containing only a person's name (e.g. footer "Гришина Л.А.")
        // with no subject, no time, no room, and no online marker.
        if (subj.empty() && !tm.name.empty() && ev.time.empty() && ev.room.empty() && !ev.is_distance) {
            std::string trimmed_work = trim_punct(clean_spaces(work));
            if (trimmed_work.size() <= tm.name.size() + 3) {
                continue;
            }
        }

        if (subj.empty()) subj = trim_punct(work);
        ev.subject = subj;

        if (!ev.subject.empty()) {
            out.push_back(std::move(ev));
        }
    }
    return out;
}

// ============================================================================
// Schedule Lesson Model & Parser (VPARE_IMPORT_SCHEDULE -> ScheduleDatabase)
// ============================================================================

struct LessonItem {
    std::string id;
    std::string subject;
    std::string raw_text;
    std::string teacher;
    std::string room;
    std::string building;
    std::string type = "other"; // lecture | practice | lab | distance | eor | cor | other
    std::string url;
    bool is_additional = false;
    std::string week_type = "all"; // all | odd | even
    int week_start = 1;
    int week_end = 18;
    std::vector<int> weeks;
    std::string time;
    std::string time_start;
    std::string time_end;
};

struct DayBucket {
    std::string day_name;
    int day_index = 1;
    std::vector<LessonItem> lessons;
};

struct ScheduleGroup {
    std::string id;
    std::string group;
    std::string short_group;
    std::string course;
    std::string major;
    std::string specialization;
    std::map<int, DayBucket> days;
};

static std::vector<LessonItem> parse_schedule_cell(const std::string& raw, const std::string& time_str) {
    std::vector<LessonItem> out;
    if (raw.empty() || is_footer_or_junk(raw)) return out;

    auto pt = parse_time_range(time_str);
    std::string t_disp = pt.valid ? pt.display : clean_spaces(time_str);
    std::string t_start = pt.valid ? pt.start : "";
    std::string t_end = pt.valid ? pt.end : "";

    // Split multi-lesson cells by ';' or newline
    auto parts = split_session_cell_segments(raw);
    for (const auto& part : parts) {
        if (part.size() < 4 || is_footer_or_junk(part)) continue;
        std::string low = utf8_lower(part);
        LessonItem l;
        l.raw_text = part;
        l.time = t_disp;
        l.time_start = t_start;
        l.time_end = t_end;

        // Week parity
        if (contains_ci(low, "н/н") || contains_ci(low, "нечет") || contains_ci(low, "нечёт")) {
            l.week_type = "odd";
        } else if (contains_ci(low, "ч/н") || contains_ci(low, "четн") || contains_ci(low, "чётн")) {
            l.week_type = "even";
        }

        // Week range e.g. "1-17 нед" or "10-18 нед"
        size_t ned_pos = low.find("нед");
        if (ned_pos != std::string::npos) {
            size_t scan_start = ned_pos > 24 ? ned_pos - 24 : 0;
            std::string sub = low.substr(scan_start, ned_pos - scan_start);
            // Parse integers & ranges inside sub
            std::vector<int> nums;
            bool has_dash = false;
            for (size_t k = 0; k < sub.size();) {
                if (std::isdigit(static_cast<unsigned char>(sub[k]))) {
                    size_t ds = k;
                    while (k < sub.size() && std::isdigit(static_cast<unsigned char>(sub[k]))) ++k;
                    int v = 0;
                    if (parse_bounded_int(std::string_view(sub).substr(ds, k - ds), 1, 24, v)) {
                        nums.push_back(v);
                    }
                } else {
                    if (sub[k] == '-') has_dash = true;
                    ++k;
                }
            }
            if (nums.size() == 2 && has_dash && nums[0] <= nums[1]) {
                l.week_start = nums[0];
                l.week_end = nums[1];
            } else if (nums.size() == 1) {
                l.week_start = nums[0];
                l.week_end = nums[0];
            } else if (nums.size() > 2 && !has_dash) {
                std::sort(nums.begin(), nums.end());
                nums.erase(std::unique(nums.begin(), nums.end()), nums.end());
                l.weeks = nums;
                l.week_start = nums.front();
                l.week_end = nums.back();
            }
        }

        // Lesson type (strictly conformant to AGENTS.md Rule 4 enum)
        auto loc = extract_location(part);
        l.room = loc.room;
        l.building = loc.building;
        if (contains_ci(low, "эор")) l.type = "eor";
        else if (contains_ci(low, "цор")) l.type = "cor";
        else if (loc.is_distance) l.type = "distance";
        else if (contains_ci(low, "(лаб") || contains_ci(low, "лаб.") || contains_ci(low, "лаб ") || contains_ci(low, "лаборат")) l.type = "lab";
        else if (contains_ci(low, "(пр") || contains_ci(low, "пр.") || contains_ci(low, "практ")) l.type = "practice";
        else if (contains_ci(low, "(л)") || contains_ci(low, "(лек") || contains_ci(low, "лек.") || contains_ci(low, "лекц")) l.type = "lecture";
        else l.type = "other";

        auto tm = extract_teacher(part);
        l.teacher = tm.name;

        size_t cut = part.size();
        if (tm.start != std::string::npos) cut = std::min(cut, tm.start);
        if (loc.cut_pos != std::string::npos) cut = std::min(cut, loc.cut_pos);
        std::string subj = clean_spaces(part.substr(0, cut));
        // Strip leading "(1-17 нед.)" or "(н/н)" parenthetical
        if (!subj.empty() && subj[0] == '(') {
            size_t closep = subj.find(')');
            if (closep != std::string::npos && closep < 36) {
                subj = clean_spaces(subj.substr(closep + 1));
            }
        }
        l.subject = trim_punct(subj);
        if (l.subject.empty()) l.subject = trim_punct(part);

        out.push_back(std::move(l));
    }
    return out;
}

// ============================================================================
// Sheet Table Dispatch (Schedule vs Session)
// ============================================================================

struct HeaderBlock {
    int group_row = 0;
    int col = 0;
    std::string group_name;
    std::string course;
    std::string major;
    int date_or_day_col = 1;
    int time_col = 0; // >0 if separate time column exists (like schedule & zachety)
};

static std::vector<HeaderBlock> detect_group_columns(const SheetTable& sheet) {
    std::vector<HeaderBlock> blocks;
    // Scan first 30 non-empty rows for rows containing >= 2 KFU group codes (or >= 1 on single-group sheet)
    int best_header_row = 0;
    int best_count = 0;
    for (const auto& [r, cols] : sheet.cells) {
        if (r > 40) break;
        int cnt = 0;
        for (const auto& [c, v] : cols) {
            std::string gclean;
            if (is_kfu_group_header(v, gclean)) ++cnt;
        }
        if (cnt > best_count) {
            best_count = cnt;
            best_header_row = r;
        }
    }
    if (best_header_row == 0) return blocks;

    const auto& hdr_row = sheet.cells.at(best_header_row);

    // Find all date/day/time columns on header row or adjacent row
    std::vector<int> anchor_cols;
    for (const auto& [c, v] : hdr_row) {
        std::string low = utf8_lower(v);
        if (contains_ci(low, "дат") || contains_ci(low, "день")) {
            anchor_cols.push_back(c);
        }
    }
    if (anchor_cols.empty()) {
        // Detect date/weekday columns directly from data rows below header
        std::map<int, int> col_hits;
        int checked_rows = 0;
        for (const auto& [r, cols] : sheet.cells) {
            if (r <= best_header_row) continue;
            if (++checked_rows > 25) break;
            for (const auto& [c, v] : cols) {
                std::string low = utf8_lower(v);
                if (parse_weekday_index(low) > 0 || parse_russian_month(low) > 0) {
                    col_hits[c]++;
                }
            }
        }
        for (const auto& [c, hits] : col_hits) {
            if (hits >= 3) anchor_cols.push_back(c);
        }
    }
    if (anchor_cols.empty()) anchor_cols.push_back(1);
    std::sort(anchor_cols.begin(), anchor_cols.end());

    // Helper: check if column `c` contains times (e.g. "8.30-10.00") below header
    auto looks_like_time_col = [&](int c) -> bool {
        int hits = 0, checked = 0;
        for (const auto& [r, cols] : sheet.cells) {
            if (r <= best_header_row) continue;
            if (++checked > 20) break;
            auto it = cols.find(c);
            if (it != cols.end()) {
                auto pt = parse_time_range(it->second);
                if (pt.valid && it->second.size() <= 18) ++hits;
            }
        }
        return hits >= 2;
    };

    // Gather courses & majors from row above header (best_header_row - 1)
    int meta_row = best_header_row - 1;
    std::map<int, std::string> course_anchors;
    if (meta_row >= 1 && sheet.cells.count(meta_row)) {
        for (const auto& [c, v] : sheet.cells.at(meta_row)) {
            std::string low = utf8_lower(v);
            if (contains_ci(low, "курс") && v.size() <= 35) {
                course_anchors[c] = clean_spaces(v);
            }
        }
    }

    for (const auto& [c, v] : hdr_row) {
        std::string gclean;
        if (!is_kfu_group_header(v, gclean)) continue;

        HeaderBlock hb;
        hb.group_row = best_header_row;
        hb.col = c;
        hb.group_name = gclean;

        // Nearest anchor column strictly to the left of `c`
        int anchor = anchor_cols.front();
        for (int ac : anchor_cols) {
            if (ac < c) anchor = ac;
            else break;
        }
        hb.date_or_day_col = anchor;
        if (looks_like_time_col(anchor + 1)) {
            hb.time_col = anchor + 1;
        }

        // Course from nearest course anchor <= c
        for (const auto& [cc, cv] : course_anchors) {
            if (cc <= c) hb.course = cv;
            else break;
        }
        if (hb.course.empty()) {
            std::string low_sheet = utf8_lower(sheet.name);
            if (contains_ci(low_sheet, "курс")) hb.course = sheet.name;
        }

        // Major from meta_row at same col, or from row immediately below group header (e.g. IVMIIT credits XLSX)
        if (meta_row >= 1) {
            std::string maj = sheet.get(meta_row, c);
            if (!maj.empty() && !contains_ci(utf8_lower(maj), "курс")) {
                hb.major = maj;
            }
        }
        if (hb.major.empty()) {
            std::string below = sheet.get(best_header_row + 1, c);
            if (looks_like_major_header_cell(below)) {
                hb.major = clean_spaces(below);
            }
        }

        blocks.push_back(std::move(hb));
    }

    return blocks;
}

static std::string serialize_session_json(
    VpareImportKind kind,
    const std::string& filename,
    const AcademicContext& ctx,
    const std::map<std::string, SessionGroup>& groups,
    int& out_groups,
    int& out_items
) {
    std::string j;
    j.reserve(32768);
    j += "{\n  \"version\": 1,\n  \"kind\": ";
    json_escape_append(j, kind == VPARE_IMPORT_CREDITS ? "credits" : "exams");
    j += ",\n  \"sourceFile\": ";
    json_escape_append(j, filename);
    j += ",\n  \"academicYear\": ";
    json_escape_append(j, ctx.academic_year);
    j += ",\n  \"semester\": ";
    json_escape_append(j, ctx.semester_label);
    j += ",\n  \"groups\": [";

    out_groups = 0;
    out_items = 0;
    bool first_g = true;
    for (const auto& [gid, grp] : groups) {
        if (grp.events.empty()) continue;
        if (!first_g) j += ",";
        first_g = false;
        ++out_groups;

        // Sort events deterministically by (date, timeStart, kind, subject)
        auto events = grp.events;
        std::sort(events.begin(), events.end(), [](const SessionEvent& a, const SessionEvent& b) {
            if (a.date != b.date) return a.date < b.date;
            if (a.time_start != b.time_start) return a.time_start < b.time_start;
            if (a.kind != b.kind) return a.kind < b.kind;
            return a.subject < b.subject;
        });

        j += "\n    {\n      \"id\": ";
        json_escape_append(j, grp.id);
        j += ",\n      \"group\": ";
        json_escape_append(j, grp.group);
        j += ",\n      \"course\": ";
        json_escape_append(j, grp.course);
        j += ",\n      \"major\": ";
        json_escape_append(j, grp.major);
        j += ",\n      \"events\": [";

        int ev_idx = 0;
        for (const auto& ev : events) {
            if (ev_idx > 0) j += ",";
            ++ev_idx;
            ++out_items;
            std::string eid = grp.id + "-" + (ev.date.empty() ? "undated" : ev.date) + "-" + std::to_string(ev_idx);
            j += "\n        {\n          \"id\": ";
            json_escape_append(j, eid);
            j += ",\n          \"kind\": ";
            json_escape_append(j, ev.kind);
            j += ",\n          \"date\": ";
            json_escape_append(j, ev.date);
            j += ",\n          \"dateLabel\": ";
            json_escape_append(j, ev.date_label);
            j += ",\n          \"time\": ";
            json_escape_append(j, ev.time);
            j += ",\n          \"timeStart\": ";
            json_escape_append(j, ev.time_start);
            j += ",\n          \"timeEnd\": ";
            json_escape_append(j, ev.time_end);
            j += ",\n          \"subject\": ";
            json_escape_append(j, ev.subject);
            j += ",\n          \"teacher\": ";
            json_escape_append(j, ev.teacher);
            j += ",\n          \"room\": ";
            json_escape_append(j, ev.room);
            j += ",\n          \"building\": ";
            json_escape_append(j, ev.building);
            j += ",\n          \"isDistance\": ";
            j += (ev.is_distance ? "true" : "false");
            j += ",\n          \"subgroup\": ";
            if (ev.subgroup > 0) j += std::to_string(ev.subgroup);
            else j += "null";
            j += ",\n          \"isElective\": ";
            j += (ev.is_elective ? "true" : "false");
            j += ",\n          \"rawText\": ";
            json_escape_append(j, ev.raw_text);
            j += "\n        }";
        }
        j += "\n      ]\n    }";
    }
    j += "\n  ]\n}\n";
    return j;
}

static std::string serialize_schedule_json(
    const std::string& filename,
    const AcademicContext& ctx,
    const std::map<std::string, ScheduleGroup>& groups,
    int& out_groups,
    int& out_items
) {
    std::string start_date = ctx.semester_num == 1
        ? (std::to_string(ctx.start_year) + "-09-01")
        : (std::to_string(ctx.end_year) + "-02-09");
    std::string end_date = ctx.semester_num == 1
        ? (std::to_string(ctx.end_year) + "-01-25")
        : (std::to_string(ctx.end_year) + "-06-30");

    std::string j;
    j.reserve(65536);
    j += "{\n  \"version\": 4,\n  \"schemaVersion\": \"1.0\",\n  \"semester\": ";
    json_escape_append(j, ctx.semester_label);
    j += ",\n  \"semesterMeta\": {\n    \"semesterNumber\": " + std::to_string(ctx.semester_num) +
         ",\n    \"academicYear\": ";
    json_escape_append(j, ctx.academic_year);
    j += ",\n    \"startDate\": ";
    json_escape_append(j, start_date);
    j += ",\n    \"endDate\": ";
    json_escape_append(j, end_date);
    j += ",\n    \"academicWeeksCount\": 18,\n    \"weekParityRule\": \"odd_first\"\n  },\n  \"updatedAt\": \"\",\n  \"sourceUrl\": ";
    json_escape_append(j, "local://" + filename);
    j += ",\n  \"groups\": [";

    out_groups = 0;
    out_items = 0;
    bool first_g = true;
    for (const auto& [gid, grp] : groups) {
        bool has_any = false;
        for (const auto& [di, db] : grp.days) if (!db.lessons.empty()) { has_any = true; break; }
        if (!has_any) continue;

        if (!first_g) j += ",";
        first_g = false;
        ++out_groups;

        j += "\n    {\n      \"id\": ";
        json_escape_append(j, grp.id);
        j += ",\n      \"group\": ";
        json_escape_append(j, grp.group);
        j += ",\n      \"shortGroup\": ";
        json_escape_append(j, grp.short_group);
        j += ",\n      \"course\": ";
        json_escape_append(j, grp.course);
        j += ",\n      \"major\": ";
        json_escape_append(j, grp.major);
        j += ",\n      \"specialization\": ";
        json_escape_append(j, grp.specialization);
        j += ",\n      \"days\": [";

        bool first_d = true;
        int lid_seq = 0;
        for (const auto& [di, db] : grp.days) {
            if (db.lessons.empty()) continue;
            if (!first_d) j += ",";
            first_d = false;
            j += "\n        {\n          \"dayName\": ";
            json_escape_append(j, db.day_name);
            j += ",\n          \"dayIndex\": " + std::to_string(db.day_index);
            j += ",\n          \"lessons\": [";

            bool first_l = true;
            for (const auto& l : db.lessons) {
                if (!first_l) j += ",";
                first_l = false;
                ++lid_seq;
                ++out_items;
                std::string lid = grp.id + "-" + std::to_string(lid_seq);
                j += "\n            {\n              \"id\": ";
                json_escape_append(j, lid);
                j += ",\n              \"subject\": ";
                json_escape_append(j, l.subject);
                j += ",\n              \"rawText\": ";
                json_escape_append(j, l.raw_text);
                j += ",\n              \"teacher\": ";
                json_escape_append(j, l.teacher);
                j += ",\n              \"room\": ";
                json_escape_append(j, l.room);
                j += ",\n              \"building\": ";
                json_escape_append(j, l.building);
                j += ",\n              \"type\": ";
                json_escape_append(j, l.type);
                j += ",\n              \"url\": ";
                json_escape_append(j, l.url);
                j += ",\n              \"isAdditional\": false,\n              \"weekType\": ";
                json_escape_append(j, l.week_type);
                j += ",\n              \"weekStart\": " + std::to_string(l.week_start);
                j += ",\n              \"weekEnd\": " + std::to_string(l.week_end);
                if (!l.weeks.empty()) {
                    j += ",\n              \"weeks\": [";
                    for (size_t wi = 0; wi < l.weeks.size(); ++wi) {
                        if (wi > 0) j += ", ";
                        j += std::to_string(l.weeks[wi]);
                    }
                    j += "]";
                }
                j += ",\n              \"time\": ";
                json_escape_append(j, l.time);
                j += ",\n              \"timeStart\": ";
                json_escape_append(j, l.time_start);
                j += ",\n              \"timeEnd\": ";
                json_escape_append(j, l.time_end);
                j += "\n            }";
            }
            j += "\n          ]\n        }";
        }
        j += "\n      ]\n    }";
    }
    j += "\n  ]\n}\n";
    return j;
}

static VpareParseResult make_error(const std::string& msg) {
    VpareParseResult res{};
    res.ok = 0;
    if (msg.size() < std::numeric_limits<size_t>::max()) {
        res.error_utf8 = static_cast<char*>(std::malloc(msg.size() + 1));
        if (res.error_utf8) std::memcpy(res.error_utf8, msg.c_str(), msg.size() + 1);
    }
    return res;
}

static VpareParseResult make_success(const std::string& json, int groups, int items, int warnings) {
    if (json.size() == std::numeric_limits<size_t>::max()) {
        return make_error("Output JSON size overflow");
    }
    char* buf = static_cast<char*>(std::malloc(json.size() + 1));
    if (!buf) {
        return make_error("Out of memory allocating JSON result");
    }
    std::memcpy(buf, json.c_str(), json.size() + 1);
    VpareParseResult res{};
    res.ok = 1;
    res.json_len = json.size();
    res.json_utf8 = buf;
    res.groups_count = groups;
    res.items_count = items;
    res.warnings_count = warnings;
    return res;
}

static VpareParseResult parse_sheets_internal(
    const std::vector<SheetTable>& sheets,
    VpareImportKind kind,
    const std::string& filename
) {
    AcademicContext ctx = detect_academic_context(filename, sheets);
    int warnings = 0;

    if (kind == VPARE_IMPORT_SCHEDULE) {
        std::map<std::string, ScheduleGroup> groups;
        for (const auto& sheet : sheets) {
            auto headers = detect_group_columns(sheet);
            if (headers.empty()) continue;

            // Track current weekday per anchor column
            std::map<int, int> current_day_by_anchor;
            std::map<int, std::string> current_time_by_col;

            for (const auto& [r, row_cells] : sheet.cells) {
                if (r <= headers.front().group_row) continue;

                // Update anchor weekday & time values on this row
                for (const auto& hb : headers) {
                    auto dit = row_cells.find(hb.date_or_day_col);
                    if (dit != row_cells.end()) {
                        int d_idx = parse_weekday_index(utf8_lower(dit->second));
                        if (d_idx >= 1 && d_idx <= 7) current_day_by_anchor[hb.date_or_day_col] = d_idx;
                    }
                    if (hb.time_col > 0) {
                        auto tit = row_cells.find(hb.time_col);
                        if (tit != row_cells.end() && !tit->second.empty()) {
                            current_time_by_col[hb.time_col] = tit->second;
                        }
                    }
                }

                for (const auto& hb : headers) {
                    auto cit = row_cells.find(hb.col);
                    if (cit == row_cells.end() || cit->second.empty()) continue;

                    int d_idx = current_day_by_anchor[hb.date_or_day_col];
                    if (d_idx < 1 || d_idx > 6) {
                        ++warnings;
                        continue;
                    }
                    std::string t_str = hb.time_col > 0 ? current_time_by_col[hb.time_col] : "";
                    auto lessons = parse_schedule_cell(cit->second, t_str);
                    if (lessons.empty()) continue;

                    auto& grp = groups[hb.group_name];
                    if (grp.id.empty()) {
                        grp.id = hb.group_name;
                        grp.group = hb.group_name;
                        grp.short_group = hb.group_name;
                        grp.course = hb.course;
                        grp.major = hb.major;
                    }
                    auto& day = grp.days[d_idx];
                    day.day_index = d_idx;
                    day.day_name = weekday_name_ru(d_idx);
                    for (auto& l : lessons) {
                        // Deduplicate identical (timeStart, rawText)
                        bool dup = false;
                        for (const auto& ex : day.lessons) {
                            if (ex.time_start == l.time_start && ex.raw_text == l.raw_text) { dup = true; break; }
                        }
                        if (!dup) day.lessons.push_back(std::move(l));
                    }
                }
            }
        }

        int gcnt = 0, icnt = 0;
        std::string json = serialize_schedule_json(filename, ctx, groups, gcnt, icnt);
        if (gcnt == 0 || icnt == 0) {
            return make_error("No schedule lessons could be extracted from this file");
        }
        return make_success(json, gcnt, icnt, warnings);
    }

    // Session mode: VPARE_IMPORT_EXAMS or VPARE_IMPORT_CREDITS
    std::map<std::string, SessionGroup> groups;
    for (const auto& sheet : sheets) {
        auto headers = detect_group_columns(sheet);
        if (headers.empty()) continue;

        std::map<int, ParsedDate> current_date_by_anchor;
        std::map<int, std::string> current_time_by_col;

        for (const auto& [r, row_cells] : sheet.cells) {
            if (r <= headers.front().group_row) continue;

            for (const auto& hb : headers) {
                auto dit = row_cells.find(hb.date_or_day_col);
                if (dit != row_cells.end() && !dit->second.empty()) {
                    auto pd = parse_date_string(dit->second, ctx);
                    if (pd.valid) current_date_by_anchor[hb.date_or_day_col] = pd;
                }
                if (hb.time_col > 0) {
                    auto tit = row_cells.find(hb.time_col);
                    if (tit != row_cells.end() && !tit->second.empty()) {
                        current_time_by_col[hb.time_col] = tit->second;
                    }
                }
            }

            for (const auto& hb : headers) {
                auto cit = row_cells.find(hb.col);
                if (cit == row_cells.end() || cit->second.empty()) continue;

                ParsedDate pd = current_date_by_anchor[hb.date_or_day_col];
                if (!pd.valid && (looks_like_major_header_cell(cit->second) || r == hb.group_row + 1)) {
                    continue;
                }
                std::string t_fallback = hb.time_col > 0 ? current_time_by_col[hb.time_col] : "";
                auto events = parse_session_cell(cit->second, pd, t_fallback, kind);
                if (events.empty()) continue;

                auto& grp = groups[hb.group_name];
                if (grp.id.empty()) {
                    grp.id = hb.group_name;
                    grp.group = hb.group_name;
                    grp.course = hb.course;
                    grp.major = hb.major;
                }
                for (auto& ev : events) {
                    bool dup = false;
                    for (const auto& ex : grp.events) {
                        if (ex.date == ev.date && ex.time_start == ev.time_start && ex.raw_text == ev.raw_text) {
                            dup = true;
                            break;
                        }
                    }
                    if (!dup) grp.events.push_back(std::move(ev));
                }
            }
        }
    }

    int gcnt = 0, icnt = 0;
    std::string json = serialize_session_json(kind, filename, ctx, groups, gcnt, icnt);
    if (gcnt == 0 || icnt == 0) {
        return make_error("No exam or credit entries could be extracted from this file");
    }
    return make_success(json, gcnt, icnt, warnings);
}

// ============================================================================
// PDF / OCR Text & Table Payload Parser
// Accepts either plain UTF-8 lines (separated by '\n', tabs '\t' for columns)
// or structured JSON lines: { "pages": [ { "rows": [[...]], "lines": [...] } ] }
// ============================================================================

static std::vector<std::string> split_lines(std::string_view text) {
    std::vector<std::string> lines;
    size_t pos = 0;
    while (pos < text.size()) {
        size_t nl = text.find('\n', pos);
        if (nl == std::string_view::npos) nl = text.size();
        std::string line(text.substr(pos, nl - pos));
        if (!line.empty() && line.back() == '\r') line.pop_back();
        lines.push_back(std::move(line));
        pos = nl + 1;
    }
    return lines;
}

// Helper to normalize common Cyrillic OCR glitches in room/date/time cells
static std::string sanitize_ocr_room_cell(const std::string& raw, std::string& out_building) {
    auto loc = extract_location(raw);
    out_building = loc.building;
    if (!loc.room.empty()) return loc.room;
    std::string s = clean_spaces(raw);
    if (s.empty()) return {};
    // Extract leading room token like "118А", "303А", "201", "222" before street name
    size_t sp = s.find(' ');
    std::string first = (sp == std::string::npos) ? s : s.substr(0, sp);
    first = trim_punct(first);
    // Fix Cyrillic 'З' misread for digit '3' inside room numbers like "30ЗА" -> "303А"
    bool has_digit = false;
    for (char c : first) if (std::isdigit(static_cast<unsigned char>(c))) { has_digit = true; break; }
    if (has_digit) {
        std::string fixed;
        for (size_t i = 0; i < first.size();) {
            auto [cp, l] = decode_utf8(first, i);
            if (cp == 0x0417) { // Cyrillic З inside numeric room -> '3'
                fixed.push_back('3');
            } else if (cp == 0x041E) { // Cyrillic О -> '0'
                fixed.push_back('0');
            } else {
                fixed.append(first, i, l);
            }
            i += l;
        }
        return fixed;
    }
    return out_building.empty() ? s : "";
}

static std::vector<std::string> split_tabs(const std::string& line) {
    std::vector<std::string> cols;
    size_t p = 0;
    while (p <= line.size()) {
        size_t t = line.find('\t', p);
        if (t == std::string::npos) t = line.size();
        cols.push_back(clean_spaces(line.substr(p, t - p)));
        p = t + 1;
        if (t == line.size()) break;
    }
    return cols;
}

static std::vector<ParsedTime> parse_all_times_in_cell(const std::string& text) {
    std::vector<ParsedTime> res;
    size_t offset = 0;
    while (offset < text.size()) {
        auto pt = parse_time_range(text.substr(offset));
        if (!pt.valid) break;
        pt.match_start += offset;
        pt.match_end += offset;
        res.push_back(pt);
        offset = pt.match_end;
    }
    return res;
}

// Parse a row-per-event table (e.g. IFMiB / Physics PDF: Discipline | Teacher | Date | Time | Room)
static bool try_parse_row_per_event_table(
    const std::vector<std::vector<std::string>>& rows,
    std::string& active_group,
    const std::string& active_course,
    const std::string& active_major,
    const AcademicContext& ctx,
    VpareImportKind kind,
    std::map<std::string, SessionGroup>& out_groups
) {
    if (rows.size() < 2) return false;

    // If a group header row landed inside row 0 of the table (e.g., tight scan border), extract it!
    size_t row_offset = 0;
    {
        std::string r0_join;
        for (const auto& cell : rows[0]) {
            if (!cell.empty()) {
                if (!r0_join.empty()) r0_join.push_back(' ');
                r0_join += cell;
            }
        }
        std::string g_in_r0 = extract_first_group_in_text(r0_join);
        if (!g_in_r0.empty() && !parse_date_string(r0_join, ctx).valid) {
            active_group = g_in_r0;
            std::string r0_low = utf8_lower(r0_join);
            if (!contains_ci(r0_low, "преподавател") && !contains_ci(r0_low, "дата") && !contains_ci(r0_low, "врем")) {
                row_offset = 1;
            }
        }
    }
    if (active_group.empty() || rows.size() <= row_offset + 1) return false;

    size_t max_cols = 0;
    for (size_t r = row_offset; r < rows.size(); ++r) max_cols = std::max(max_cols, rows[r].size());
    if (max_cols < 3 || max_cols > 10) return false;

    int col_subject = -1, col_teacher = -1, col_date = -1, col_time = -1, col_room = -1;
    size_t header_row = row_offset;
    int header_hits = 0;

    // 1. Inspect first 2 rows for explicit column headers
    for (size_t r = row_offset; r < std::min<size_t>(row_offset + 2, rows.size()); ++r) {
        int hits = 0;
        int cs = -1, ct = -1, cd = -1, ctm = -1, cr = -1;
        for (size_t c = 0; c < rows[r].size(); ++c) {
            std::string low = utf8_lower(rows[r][c]);
            // Remove inner spaces to catch OCR splits like "А уд." -> "ауд."
            std::string compact;
            for (char ch : low) if (ch != ' ') compact.push_back(ch);
            if (contains_ci(compact, "дисциплин") || contains_ci(compact, "предмет") || contains_ci(compact, "наименован")) { cs = static_cast<int>(c); ++hits; }
            else if (contains_ci(compact, "преподавател") || contains_ci(compact, "ф.и.о") || contains_ci(compact, "фио")) { ct = static_cast<int>(c); ++hits; }
            else if (contains_ci(compact, "дата") || contains_ci(compact, "число")) { cd = static_cast<int>(c); ++hits; }
            else if (contains_ci(compact, "врем") || contains_ci(compact, "час")) { ctm = static_cast<int>(c); ++hits; }
            else if (contains_ci(compact, "ауд") || contains_ci(compact, "каб") || contains_ci(compact, "место") || contains_ci(compact, "адрес")) { cr = static_cast<int>(c); ++hits; }
        }
        if (hits > header_hits) {
            header_hits = hits;
            header_row = r;
            col_subject = cs; col_teacher = ct; col_date = cd; col_time = ctm; col_room = cr;
        }
    }

    // Reject session-period summary tables ("Направление | Группа | Курс | Зачетная сессия | Экзаменационная сессия")
    if (header_hits == 0) {
        std::string first_two_low;
        for (size_t r = row_offset; r < std::min<size_t>(row_offset + 2, rows.size()); ++r) {
            for (const auto& cell : rows[r]) {
                first_two_low += " " + utf8_lower(cell);
            }
        }
        bool has_period_cols = (contains_ci(first_two_low, "зачетная сессия") || contains_ci(first_two_low, "зачётная сессия"))
            && contains_ci(first_two_low, "экзаменационная сессия");
        if (has_period_cols) return false;
    }

    size_t data_start = (header_hits >= 2) ? (header_row + 1) : 0;

    // 2. Infer any missing columns from actual row content (handles missing/empty header cells!)
    std::vector<int> strict_date_hits(max_cols, 0), date_hits(max_cols, 0);
    std::vector<int> pure_time_hits(max_cols, 0), time_hits(max_cols, 0);
    std::vector<int> teacher_hits(max_cols, 0), loc_hits(max_cols, 0);
    std::vector<size_t> text_len(max_cols, 0);
    for (size_t r = data_start; r < rows.size(); ++r) {
        for (size_t c = 0; c < rows[r].size(); ++c) {
            const auto& v = rows[r][c];
            if (v.empty()) continue;
            text_len[c] += v.size();
            auto pd_probe = parse_date_string(v, ctx);
            if (pd_probe.valid) {
                ++date_hits[c];
                if (pd_probe.has_explicit_marker) ++strict_date_hits[c];
            }
            auto pt_probe = parse_time_range(v);
            if (pt_probe.valid) {
                ++time_hits[c];
                // Unambiguous time: uses ':', is a time range, or is rejected as a date (e.g. "08.30", "10.10")
                if (!pd_probe.valid || !pt_probe.end.empty() || v.find(':') != std::string::npos) {
                    ++pure_time_hits[c];
                }
            }
            if (!extract_teacher(v).name.empty()) ++teacher_hits[c];
            auto loc = extract_location(v);
            if (!loc.building.empty() || !loc.room.empty() || loc.is_distance) ++loc_hits[c];
        }
    }

    auto pick_best = [&](const auto& scores, size_t min_score, std::initializer_list<int> used) -> int {
        int best_c = -1;
        size_t best_s = 0;
        for (size_t c = 0; c < scores.size(); ++c) {
            bool taken = false;
            for (int u : used) if (u == static_cast<int>(c)) taken = true;
            if (taken) continue;
            size_t sc = static_cast<size_t>(scores[c]);
            if (sc >= min_score && (best_c < 0 || sc > best_s)) {
                best_s = sc;
                best_c = static_cast<int>(c);
            }
        }
        return best_c;
    };

    if (col_date < 0) col_date = pick_best(strict_date_hits, 1, {col_subject, col_teacher, col_time, col_room});
    if (col_time < 0) col_time = pick_best(pure_time_hits, 1, {col_subject, col_teacher, col_date, col_room});
    if (col_date < 0) col_date = pick_best(date_hits, 1, {col_subject, col_teacher, col_time, col_room});
    if (col_time < 0) col_time = pick_best(time_hits, 1, {col_subject, col_teacher, col_date, col_room});
    if (col_teacher < 0) col_teacher = pick_best(teacher_hits, 1, {col_subject, col_date, col_time, col_room});
    if (col_room < 0) col_room = pick_best(loc_hits, 1, {col_subject, col_teacher, col_date, col_time});
    if (col_subject < 0) col_subject = pick_best(text_len, 4, {col_teacher, col_date, col_time, col_room});

    if (col_subject < 0 || (col_date < 0 && col_time < 0)) return false;
    // Without recognized schedule headers, require at least one schedule signal beyond dates
    // (time, teacher, or room) so arbitrary date/group tables are never misparsed as exams.
    if (header_hits == 0 && col_time < 0 && col_teacher < 0 && col_room < 0) return false;

    int added = 0;
    auto& grp = out_groups[active_group];
    if (grp.id.empty()) {
        grp.id = active_group;
        grp.group = active_group;
        grp.course = active_course;
        grp.major = active_major;
    }

    ParsedDate last_valid_date;
    for (size_t r = data_start; r < rows.size(); ++r) {
        auto cell_at = [&](int c) -> std::string {
            return (c >= 0 && static_cast<size_t>(c) < rows[r].size()) ? rows[r][static_cast<size_t>(c)] : "";
        };

        std::string subj = trim_punct(cell_at(col_subject));
        std::string teacher_raw = cell_at(col_teacher);
        std::string date_raw = cell_at(col_date);
        std::string time_raw = cell_at(col_time);
        std::string room_raw = cell_at(col_room);

        if (subj.empty() || is_footer_or_junk(subj)) continue;
        // Skip rows where the "subject" cell is just a group code (e.g. "06-152")
        if (extract_first_group_in_text(subj) == subj) continue;
        // Skip repeated header rows inside continued tables
        std::string subj_low = utf8_lower(subj);
        if (contains_ci(subj_low, "дисциплина") && subj.size() < 24) continue;

        auto pd = parse_date_string(date_raw, ctx);
        // Never misparse a bare HH.MM bell time (e.g. "10.10") in time_raw as a DD.MM date (Oct 10):
        // require an explicit year, Russian month name, or weekday when falling back to time_raw.
        if (!pd.valid && !time_raw.empty()) {
            pd = parse_date_string(time_raw, ctx, /*require_explicit=*/true);
        }
        // If date_raw held a shifted time (e.g. "10.10" / "12.10") and time_raw is empty, treat it as time.
        if (!pd.valid && !date_raw.empty() && time_raw.empty() && parse_time_range(date_raw).valid) {
            time_raw = date_raw;
            date_raw.clear();
        }
        if (pd.valid) {
            last_valid_date = pd;
        } else if (date_raw.empty() && !time_raw.empty() && parse_time_range(time_raw).valid && last_valid_date.valid) {
            // Inherit vertically merged date cell from the preceding row in the same group table.
            pd = last_valid_date;
        }
        if (!pd.valid && date_raw.empty() && time_raw.empty()) {
            // Continuation line of previous row's wrapped subject (when a cell split across rows)
            if (!grp.events.empty() && !subj.empty() && teacher_raw.empty()) {
                grp.events.back().subject += " " + subj;
            }
            continue;
        }

        // Clean teacher cell (strip stray OCR leading '|' or trailing '»', preserve trailing '.' on initials)
        std::string teacher = clean_spaces(teacher_raw);
        while (!teacher.empty() && (teacher.front() == '|' || teacher.front() == '/' || teacher.front() == ',' || teacher.front() == '.')) teacher.erase(teacher.begin());
        while (!teacher.empty() && (teacher.back() == '|' || teacher.back() == '/' || teacher.back() == ',' || teacher.back() == ';')) teacher.pop_back();
        teacher = clean_spaces(teacher);

        std::string building;
        std::string room = sanitize_ocr_room_cell(room_raw, building);
        auto room_loc = extract_location(room_raw);
        bool is_dist = room_loc.is_distance || contains_ci(utf8_lower(subj), "дистанц");

        auto times = parse_all_times_in_cell(time_raw);
        if (times.empty()) {
            times.push_back(ParsedTime{});
        }

        std::string row_low = utf8_lower(subj + " " + time_raw + " " + room_raw);
        std::string ev_kind;
        if (contains_ci(row_low, "консультац")) ev_kind = "consultation";
        else if (kind == VPARE_IMPORT_CREDITS) {
            ev_kind = (contains_ci(row_low, "диф") || contains_ci(row_low, "оценк")) ? "diff_credit" : "credit";
        } else {
            if (contains_ci(row_low, "диф. зач") || contains_ci(row_low, "диф.зач")) ev_kind = "diff_credit";
            else if (contains_ci(row_low, "зачет") || contains_ci(row_low, "зачёт")) ev_kind = "credit";
            else ev_kind = "exam";
        }

        for (size_t ti = 0; ti < times.size(); ++ti) {
            SessionEvent ev;
            ev.kind = ev_kind;
            ev.date = pd.iso;
            ev.date_label = pd.valid ? pd.label : date_raw;
            if (times[ti].valid) {
                ev.time = times[ti].display;
                ev.time_start = times[ti].start;
                ev.time_end = times[ti].end;
            } else {
                ev.time = time_raw;
            }
            ev.subject = subj;
            ev.teacher = teacher;
            ev.room = room;
            ev.building = building;
            ev.is_distance = is_dist;
            ev.is_elective = contains_ci(row_low, "по выбору");
            if (times.size() == 2) {
                ev.subgroup = static_cast<int>(ti + 1);
            } else if (contains_ci(row_low, "1 подгруп") || contains_ci(row_low, "1 п/г")) {
                ev.subgroup = 1;
            } else if (contains_ci(row_low, "2 подгруп") || contains_ci(row_low, "2 п/г")) {
                ev.subgroup = 2;
            }
            ev.raw_text = subj + " | " + teacher + " | " + date_raw + " | " + time_raw + " | " + room_raw;

            bool dup = false;
            for (const auto& ex : grp.events) {
                if (ex.date == ev.date && ex.time_start == ev.time_start && ex.subject == ev.subject && ex.subgroup == ev.subgroup) {
                    dup = true;
                    break;
                }
            }
            if (!dup) {
                grp.events.push_back(std::move(ev));
                ++added;
            }
        }
    }
    return added > 0;
}

struct ParsedDateRange {
    std::string start_iso;
    std::string display;       // "11.01.2027 – 25.01.2027"
    std::string short_display; // "11.01 – 25.01"
};

static std::vector<std::string> extract_all_groups_in_text(const std::string& text) {
    std::vector<std::string> out;
    size_t i = 0;
    while (i < text.size()) {
        // Group code pattern: 2 digits + '-' (or '.'+digit+'-') + 3..4 digits
        if (i + 5 < text.size() &&
            std::isdigit(static_cast<unsigned char>(text[i])) &&
            std::isdigit(static_cast<unsigned char>(text[i + 1])) &&
            (i == 0 || !std::isdigit(static_cast<unsigned char>(text[i - 1])))) {
            size_t p = i + 2;
            if (p + 2 < text.size() && text[p] == '.' && std::isdigit(static_cast<unsigned char>(text[p + 1]))) {
                p += 2;
            }
            if (p < text.size() && (text[p] == '-' || text[p] == '_')) {
                size_t ds = p + 1;
                size_t de = ds;
                while (de < text.size() && std::isdigit(static_cast<unsigned char>(text[de]))) ++de;
                if (de - ds >= 3 && de - ds <= 4) {
                    std::string code = text.substr(i, de - i);
                    for (char& ch : code) if (ch == '_') ch = '-';
                    bool dup = false;
                    for (const auto& ex : out) if (ex == code) { dup = true; break; }
                    if (!dup) out.push_back(code);
                    i = de;
                    continue;
                }
            }
        }
        ++i;
    }
    return out;
}

static std::vector<ParsedDateRange> extract_all_date_ranges(const std::string& raw, const AcademicContext& ctx) {
    std::vector<ParsedDateRange> out;
    // Scan for DD.MM[. ]YYYY (or DD.MM) followed by '-' / en-dash / em-dash and another DD.MM[. ]YYYY
    auto parse_one = [&](size_t pos, size_t& end_pos, int& d, int& m, int& y) -> bool {
        if (pos + 4 >= raw.size() || !std::isdigit(static_cast<unsigned char>(raw[pos]))) return false;
        if (pos > 0 && (std::isdigit(static_cast<unsigned char>(raw[pos - 1])) || raw[pos - 1] == '.')) return false;
        size_t j = pos;
        d = 0; m = 0; y = 0;
        while (j < raw.size() && std::isdigit(static_cast<unsigned char>(raw[j])) && j - pos < 2) d = d * 10 + (raw[j++] - '0');
        if (j >= raw.size() || raw[j] != '.') return false;
        ++j;
        size_t ms = j;
        while (j < raw.size() && std::isdigit(static_cast<unsigned char>(raw[j])) && j - ms < 2) m = m * 10 + (raw[j++] - '0');
        if (j == ms || d < 1 || d > 31 || m < 1 || m > 12) return false;
        if (j < raw.size() && raw[j] == '.') {
            ++j;
            while (j < raw.size() && raw[j] == ' ') ++j; // tolerate typo "11.01. 2027"
            size_t ys = j;
            while (j < raw.size() && std::isdigit(static_cast<unsigned char>(raw[j])) && j - ys < 4) y = y * 10 + (raw[j++] - '0');
            if (j - ys == 2) y += 2000;
            else if (j - ys != 4) return false;
            if (y < 2020 || y > 2035) return false;
        } else {
            y = (m >= 9) ? ctx.start_year : ctx.end_year;
        }
        end_pos = j;
        return true;
    };

    size_t i = 0;
    while (i + 12 < raw.size()) {
        int d1 = 0, m1 = 0, y1 = 0;
        size_t e1 = 0;
        if (parse_one(i, e1, d1, m1, y1)) {
            size_t k = e1;
            while (k < raw.size() && raw[k] == ' ') ++k;
            bool is_dash = false;
            if (k < raw.size() && raw[k] == '-') { is_dash = true; ++k; }
            else if (k + 2 < raw.size() && static_cast<unsigned char>(raw[k]) == 0xE2 &&
                     static_cast<unsigned char>(raw[k + 1]) == 0x80 &&
                     (static_cast<unsigned char>(raw[k + 2]) == 0x93 || static_cast<unsigned char>(raw[k + 2]) == 0x94)) {
                is_dash = true;
                k += 3;
            }
            if (is_dash) {
                while (k < raw.size() && raw[k] == ' ') ++k;
                int d2 = 0, m2 = 0, y2 = 0;
                size_t e2 = 0;
                if (parse_one(k, e2, d2, m2, y2)) {
                    char iso[16], full[48], shrt[24];
                    std::snprintf(iso, sizeof(iso), "%04d-%02d-%02d", y1, m1, d1);
                    std::snprintf(full, sizeof(full), "%02d.%02d.%04d \xE2\x80\x93 %02d.%02d.%04d", d1, m1, y1, d2, m2, y2);
                    std::snprintf(shrt, sizeof(shrt), "%02d.%02d \xE2\x80\x93 %02d.%02d", d1, m1, d2, m2);
                    out.push_back({iso, full, shrt});
                    i = e2;
                    continue;
                }
            }
        }
        ++i;
    }
    return out;
}

static bool starts_with_fgos_code(const std::string& s) {
    return s.size() >= 8 &&
        std::isdigit(static_cast<unsigned char>(s[0])) &&
        std::isdigit(static_cast<unsigned char>(s[1])) &&
        s[2] == '.' &&
        std::isdigit(static_cast<unsigned char>(s[3])) &&
        std::isdigit(static_cast<unsigned char>(s[4])) &&
        s[5] == '.' &&
        std::isdigit(static_cast<unsigned char>(s[6])) &&
        std::isdigit(static_cast<unsigned char>(s[7])) &&
        (s.size() == 8 || !std::isdigit(static_cast<unsigned char>(s[8])));
}

static std::string strip_fgos_prefix(const std::string& s) {
    if (starts_with_fgos_code(s)) return clean_spaces(s.substr(8));
    return clean_spaces(s);
}

static bool is_session_periods_summary_document(const std::vector<std::string>& lines) {
    bool mentions_sroki = false;
    bool has_credit_period_col = false;
    bool has_exam_period_col = false;
    bool has_schedule_headers = false;
    int time_count = 0;
    int date_range_count = 0;

    AcademicContext probe_ctx;
    for (const auto& raw : lines) {
        if (raw.empty() || raw == "===TABLE_START===" || raw == "===TABLE_END===" || raw == "===PAGE_BREAK===") continue;
        std::string low = utf8_lower(raw);
        if (contains_ci(low, "сроки") && (contains_ci(low, "сесси") || contains_ci(low, "экзаменац") || contains_ci(low, "зачет") || contains_ci(low, "зачёт"))) {
            mentions_sroki = true;
        }
        if (contains_ci(low, "зачетная сессия") || contains_ci(low, "зачётная сессия")) has_credit_period_col = true;
        if (contains_ci(low, "экзаменационная сессия")) has_exam_period_col = true;
        if (contains_ci(low, "преподавател") || contains_ci(low, "дисциплин") || contains_ci(low, "аудитор")) has_schedule_headers = true;
        if (parse_time_range(raw).valid) ++time_count;
        date_range_count += static_cast<int>(extract_all_date_ranges(raw, probe_ctx).size());
    }

    if (has_schedule_headers || (time_count >= 2 && date_range_count < 4)) return false;
    return (mentions_sroki && date_range_count >= 1) || (has_credit_period_col && has_exam_period_col && date_range_count >= 1);
}

static void append_period_events_for_groups(
    const std::vector<std::string>& group_codes,
    const std::vector<std::string>& profiles,
    const std::string& course_label,
    const std::vector<ParsedDateRange>& chosen_ranges,
    VpareImportKind kind,
    std::map<std::string, SessionGroup>& out_groups
) {
    if (group_codes.empty() || chosen_ranges.empty()) return;
    const bool is_credits = (kind == VPARE_IMPORT_CREDITS);
    const std::string base_title = is_credits ? "Зачётная сессия" : "Экзаменационная сессия";
    const std::string ev_kind = is_credits ? "credit" : "exam";

    std::string combined_major;
    if (!profiles.empty()) {
        combined_major = profiles[0];
        if (profiles.size() > 1) {
            // Keep clean base major without profile suffix if multiple profiles share one group
            size_t lp = combined_major.find('(');
            if (lp != std::string::npos && lp > 2) combined_major = clean_spaces(combined_major.substr(0, lp));
        }
    }

    for (const auto& gcode : group_codes) {
        auto& grp = out_groups[gcode];
        if (grp.id.empty()) {
            grp.id = gcode;
            grp.group = gcode;
            grp.course = course_label;
            grp.major = combined_major;
        }
        for (size_t idx = 0; idx < chosen_ranges.size(); ++idx) {
            const auto& r = chosen_ranges[idx];
            SessionEvent ev;
            ev.kind = ev_kind;
            ev.date = r.start_iso;
            ev.date_label = r.display;
            ev.time = r.short_display;
            ev.subject = base_title;
            if (chosen_ranges.size() > 1 && idx < profiles.size() && !profiles[idx].empty()) {
                ev.subject += " \xE2\x80\x94 " + profiles[idx];
            }
            ev.raw_text = ev.subject + " | " + r.display;

            bool dup = false;
            for (const auto& ex : grp.events) {
                if (ex.date == ev.date && ex.time == ev.time && ex.subject == ev.subject) {
                    dup = true;
                    break;
                }
            }
            if (!dup) grp.events.push_back(std::move(ev));
        }
    }
}

static VpareParseResult parse_session_periods_document(
    const std::vector<std::string>& lines,
    VpareImportKind kind,
    const std::string& filename
) {
    if (kind == VPARE_IMPORT_SCHEDULE) {
        return make_error("This PDF lists session dates (Сроки сессии). Please import it as Credits or Exams.");
    }

    SheetTable probe_sheet;
    probe_sheet.name = "PDF";
    int pr = 0;
    for (const auto& l : lines) {
        if (pr >= 30) break;
        if (!l.empty() && l != "===TABLE_START===" && l != "===TABLE_END===" && l != "===PAGE_BREAK===") {
            probe_sheet.cells[++pr][1] = l;
        }
    }
    AcademicContext ctx = detect_academic_context(filename, {probe_sheet});

    std::map<std::string, SessionGroup> groups;
    std::string active_section_course;

    auto detect_section_course = [&](const std::string& low) {
        if (contains_ci(low, "магистратур")) {
            active_section_course = "Магистратура";
            return;
        }
        if (contains_ci(low, "курс")) {
            for (size_t k = 0; k < low.size(); ++k) {
                if (low[k] >= '1' && low[k] <= '6' &&
                    (k == 0 || !std::isdigit(static_cast<unsigned char>(low[k - 1]))) &&
                    (k + 1 == low.size() || !std::isdigit(static_cast<unsigned char>(low[k + 1])))) {
                    active_section_course = std::string(1, low[k]) + " курс";
                    return;
                }
            }
        }
    };

    // Path A: structured tables (===TABLE_START=== ... ===TABLE_END=== from Windows OCR / Vision grid)
    bool has_tables = false;
    for (const auto& l : lines) if (l == "===TABLE_START===") { has_tables = true; break; }

    if (has_tables) {
        for (size_t i = 0; i < lines.size(); ++i) {
            const auto& raw = lines[i];
            if (raw == "===PAGE_BREAK===" || raw == "\f") continue;
            if (raw != "===TABLE_START===") {
                detect_section_course(utf8_lower(raw));
                continue;
            }
            std::vector<std::vector<std::string>> rows;
            ++i;
            while (i < lines.size() && lines[i] != "===TABLE_END===") {
                if (!lines[i].empty()) rows.push_back(split_tabs(lines[i]));
                ++i;
            }
            if (rows.size() < 2) continue;

            int col_major = 0, col_group = 1, col_course = 2, col_credits = 3, col_exams = 4;
            size_t data_start = 0;
            for (size_t r = 0; r < std::min<size_t>(2, rows.size()); ++r) {
                int hits = 0;
                for (size_t c = 0; c < rows[r].size(); ++c) {
                    std::string cl = utf8_lower(rows[r][c]);
                    if (contains_ci(cl, "направлен") || contains_ci(cl, "специальн")) { col_major = static_cast<int>(c); ++hits; }
                    else if (contains_ci(cl, "групп")) { col_group = static_cast<int>(c); ++hits; }
                    else if (contains_ci(cl, "курс")) { col_course = static_cast<int>(c); ++hits; }
                    else if (contains_ci(cl, "зачет") || contains_ci(cl, "зачёт")) { col_credits = static_cast<int>(c); ++hits; }
                    else if (contains_ci(cl, "экзамен")) { col_exams = static_cast<int>(c); ++hits; }
                }
                if (hits >= 2) { data_start = r + 1; break; }
            }

            auto cell_at = [&](size_t r, int c) -> std::string {
                return (c >= 0 && static_cast<size_t>(c) < rows[r].size()) ? clean_spaces(rows[r][static_cast<size_t>(c)]) : "";
            };

            for (size_t r = data_start; r < rows.size(); ++r) {
                auto gcodes = extract_all_groups_in_text(cell_at(r, col_group));
                if (gcodes.empty()) {
                    // Fallback: scan whole row if column shifted
                    std::string joined;
                    for (const auto& cell : rows[r]) joined += " " + cell;
                    gcodes = extract_all_groups_in_text(joined);
                }
                if (gcodes.empty()) continue;

                std::string major_cell = cell_at(r, col_major);
                std::vector<std::string> profiles;
                if (!major_cell.empty()) {
                    // Split multi-profile cells like "03.04.02 Физика (ПФФ) 03.04.02 Физика (МФ)"
                    std::vector<size_t> fgos_pos;
                    for (size_t k = 0; k + 8 <= major_cell.size(); ++k) {
                        if ((k == 0 || major_cell[k - 1] == ' ') && starts_with_fgos_code(major_cell.substr(k))) {
                            fgos_pos.push_back(k);
                        }
                    }
                    if (fgos_pos.size() >= 2) {
                        for (size_t fi = 0; fi < fgos_pos.size(); ++fi) {
                            size_t endp = (fi + 1 < fgos_pos.size()) ? fgos_pos[fi + 1] : major_cell.size();
                            std::string seg = strip_fgos_prefix(major_cell.substr(fgos_pos[fi], endp - fgos_pos[fi]));
                            if (!seg.empty()) profiles.push_back(seg);
                        }
                    } else {
                        profiles.push_back(strip_fgos_prefix(major_cell));
                    }
                }

                std::string c_val = cell_at(r, col_course);
                std::string course_lbl = active_section_course;
                if (c_val.size() == 1 && c_val[0] >= '1' && c_val[0] <= '6') {
                    course_lbl = active_section_course == "Магистратура"
                        ? ("Магистратура, " + c_val + " курс")
                        : (c_val + " курс");
                }

                auto cred_ranges = extract_all_date_ranges(cell_at(r, col_credits), ctx);
                auto exam_ranges = extract_all_date_ranges(cell_at(r, col_exams), ctx);
                const auto& chosen = (kind == VPARE_IMPORT_CREDITS) ? cred_ranges : exam_ranges;
                append_period_events_for_groups(gcodes, profiles, course_lbl, chosen, kind, groups);
            }
        }
    }

    // Path B: raw text-layer PDF (PDFKit on macOS/iOS, PdfRenderer on Android)
    if (groups.empty()) {
        std::vector<std::string> cur_profiles;
        std::vector<std::string> cur_groups;
        std::vector<ParsedDateRange> cur_ranges;
        std::string cur_course;

        auto flush_record = [&]() {
            if (!cur_groups.empty() && !cur_ranges.empty()) {
                size_t total = cur_ranges.size();
                size_t half = total / 2;
                std::vector<ParsedDateRange> chosen;
                if (half > 0 && total == half * 2) {
                    if (kind == VPARE_IMPORT_CREDITS) {
                        chosen.assign(cur_ranges.begin(), cur_ranges.begin() + static_cast<ptrdiff_t>(half));
                    } else {
                        chosen.assign(cur_ranges.begin() + static_cast<ptrdiff_t>(half), cur_ranges.end());
                    }
                } else {
                    chosen = cur_ranges;
                }
                append_period_events_for_groups(cur_groups, cur_profiles, cur_course, chosen, kind, groups);
            }
            cur_profiles.clear();
            cur_groups.clear();
            cur_ranges.clear();
            cur_course.clear();
        };

        for (const auto& raw : lines) {
            if (raw == "===PAGE_BREAK===" || raw == "\f" || raw == "===TABLE_START===" || raw == "===TABLE_END===") {
                flush_record();
                continue;
            }
            std::string line = clean_spaces(raw);
            if (line.empty()) continue;
            std::string low = utf8_lower(line);

            if (contains_ci(low, "сроки") && (contains_ci(low, "сесси") || contains_ci(low, "курс") || contains_ci(low, "магистратур"))) {
                flush_record();
                detect_section_course(low);
                continue;
            }
            if ((contains_ci(low, "направлен") || contains_ci(low, "специальн")) &&
                (contains_ci(low, "зачет") || contains_ci(low, "зачёт") || contains_ci(low, "экзамен"))) {
                flush_record();
                continue;
            }

            bool is_new_fgos = starts_with_fgos_code(line);
            auto line_groups = extract_all_groups_in_text(line);
            auto line_ranges = extract_all_date_ranges(line, ctx);

            // Start a new record when an FGOS code arrives after we already collected groups/ranges
            if (is_new_fgos && (!cur_groups.empty() || !cur_ranges.empty())) {
                flush_record();
            }

            // Extract profile/major text (portion before first group code or before date ranges)
            std::string text_part = line;
            if (!line_groups.empty()) {
                size_t gp = text_part.find(line_groups[0]);
                if (gp != std::string::npos) text_part = clean_spaces(text_part.substr(0, gp));
            } else if (!line_ranges.empty()) {
                text_part.clear();
            }
            if (!text_part.empty()) {
                if (starts_with_fgos_code(text_part)) {
                    cur_profiles.push_back(strip_fgos_prefix(text_part));
                } else if (!cur_profiles.empty() && cur_groups.empty() && cur_ranges.empty()) {
                    // Wrapped continuation line of the previous major name
                    cur_profiles.back() += " " + text_part;
                }
            }

            // Detect inline course digit right after the last group code (e.g. "06-609 1 04.12.2026...")
            if (!line_groups.empty()) {
                for (const auto& gc : line_groups) {
                    bool dup = false;
                    for (const auto& ex : cur_groups) if (ex == gc) { dup = true; break; }
                    if (!dup) cur_groups.push_back(gc);
                }
                size_t lp = line.rfind(line_groups.back());
                if (lp != std::string::npos) {
                    std::string after = clean_spaces(line.substr(lp + line_groups.back().size()));
                    if (!after.empty() && after[0] >= '1' && after[0] <= '6' &&
                        (after.size() == 1 || after[1] == ' ')) {
                        std::string d(1, after[0]);
                        cur_course = (active_section_course == "Магистратура")
                            ? ("Магистратура, " + d + " курс")
                            : (d + " курс");
                    }
                }
            }
            if (cur_course.empty()) cur_course = active_section_course;

            for (auto& r : line_ranges) cur_ranges.push_back(std::move(r));
        }
        flush_record();
    }

    int gcnt = 0, icnt = 0;
    std::string json = serialize_session_json(kind, filename, ctx, groups, gcnt, icnt);
    if (gcnt == 0 || icnt == 0) {
        return make_error("Could not extract session period dates from PDF");
    }
    return make_success(json, gcnt, icnt, 0);
}

static VpareParseResult parse_text_lines_internal(
    const std::string& payload,
    VpareImportKind kind,
    const std::string& filename
) {
    auto lines = split_lines(payload);
    if (lines.empty()) return make_error("Empty text payload");

    if (is_session_periods_summary_document(lines)) {
        return parse_session_periods_document(lines, kind, filename);
    }

    // 0. Structured table stream path (===TABLE_START=== ... ===TABLE_END=== from Vision RecognizeDocumentsRequest or C++20 Grid Reconstructor)
    bool has_structured_tables = false;
    for (const auto& l : lines) {
        if (l == "===TABLE_START===") { has_structured_tables = true; break; }
    }

    if (has_structured_tables && kind != VPARE_IMPORT_SCHEDULE) {
        // Build context from top header lines + filename
        SheetTable probe_sheet;
        probe_sheet.name = "PDF";
        int pr = 0;
        for (const auto& l : lines) {
            if (pr >= 40) break;
            if (l.empty() || l == "===TABLE_START===" || l == "===TABLE_END===" || l == "===PAGE_BREAK===") continue;
            probe_sheet.cells[++pr][1] = l;
        }
        AcademicContext ctx = detect_academic_context(filename, {probe_sheet});

        std::map<std::string, SessionGroup> row_table_groups;
        std::vector<SheetTable> col_table_sheets;
        std::string active_group;
        std::string active_course;
        std::string active_major;
        int tbl_idx = 0;

        for (size_t i = 0; i < lines.size(); ++i) {
            const std::string& raw = lines[i];
            if (raw == "===PAGE_BREAK===" || raw == "\f") continue;

            if (raw == "===TABLE_START===") {
                std::vector<std::vector<std::string>> tbl_rows;
                ++i;
                while (i < lines.size() && lines[i] != "===TABLE_END===") {
                    if (!lines[i].empty()) {
                        tbl_rows.push_back(split_tabs(lines[i]));
                    }
                    ++i;
                }
                if (tbl_rows.empty()) continue;

                // Check if this table already has a multi-group column header row (e.g. ITIS / IVMIIT wide grid)
                bool is_multi_group_grid = false;
                for (size_t rr = 0; rr < std::min<size_t>(3, tbl_rows.size()); ++rr) {
                    int g_hits = 0;
                    for (const auto& cell : tbl_rows[rr]) {
                        std::string gclean;
                        if (is_kfu_group_header(cell, gclean)) ++g_hits;
                    }
                    if (g_hits >= 2) {
                        is_multi_group_grid = true;
                        break;
                    }
                }

                // First try row-per-event table (IFMiB / Physics style) unless this is a multi-group column grid
                if (is_multi_group_grid || !try_parse_row_per_event_table(tbl_rows, active_group, active_course, active_major, ctx, kind, row_table_groups)) {
                    // Otherwise keep as column-per-group sheet (IVMIIT / ITIS spreadsheet-style PDF)
                    SheetTable st;
                    st.name = "Table " + std::to_string(++tbl_idx);
                    int r_offset = 0;
                    if (!active_course.empty()) {
                        st.cells[1][1] = active_course;
                        r_offset = 1;
                    }
                    for (size_t r = 0; r < tbl_rows.size(); ++r) {
                        for (size_t c = 0; c < tbl_rows[r].size(); ++c) {
                            if (!tbl_rows[r][c].empty()) {
                                int rr = static_cast<int>(r + 1 + r_offset);
                                int cc = static_cast<int>(c + 1);
                                st.cells[rr][cc] = tbl_rows[r][c];
                                st.max_row = std::max(st.max_row, rr);
                                st.max_col = std::max(st.max_col, cc);
                            }
                        }
                    }
                    if (!st.cells.empty()) col_table_sheets.push_back(std::move(st));
                }
                continue;
            }

            std::string line = clean_spaces(raw);
            if (line.empty()) continue;
            std::string low = utf8_lower(line);

            if (contains_ci(low, "курс") && line.size() <= 40) {
                active_course = line;
            }
            std::string found_g = extract_first_group_in_text(line);
            if (!found_g.empty()) {
                active_group = found_g;
                size_t gp = line.find(found_g);
                if (gp != std::string::npos) {
                    std::string tail = trim_punct(clean_spaces(line.substr(gp + found_g.size())));
                    if (!tail.empty() && tail.size() <= 80 && !parse_date_string(tail, ctx).valid) {
                        active_major = tail;
                    }
                }
            }
        }

        int gcnt = 0, icnt = 0;
        if (!row_table_groups.empty()) {
            std::string json = serialize_session_json(kind, filename, ctx, row_table_groups, gcnt, icnt);
            if (gcnt > 0 && icnt > 0) {
                return make_success(json, gcnt, icnt, 0);
            }
        }
        if (!col_table_sheets.empty()) {
            auto attempt = parse_sheets_internal(col_table_sheets, kind, filename);
            if (attempt.ok && attempt.groups_count > 0 && attempt.items_count > 0) {
                return attempt;
            }
            vpare_free_result(&attempt);
        }
    }

    // 1. Check if payload contains tab-separated table rows with >=2 group headers (spreadsheet-style PDF)
    std::vector<SheetTable> table_sheets;
    SheetTable cur_sheet;
    cur_sheet.name = "Page 1";
    int cur_row = 0;
    int page_idx = 1;
    int tab_rows = 0;

    for (const auto& line : lines) {
        if (line == "===PAGE_BREAK===" || line == "\f") {
            if (!cur_sheet.cells.empty()) table_sheets.push_back(std::move(cur_sheet));
            cur_sheet = SheetTable{};
            cur_sheet.name = "Page " + std::to_string(++page_idx);
            cur_row = 0;
            continue;
        }
        if (line == "===TABLE_START===" || line == "===TABLE_END===") continue;
        if (line.find('\t') != std::string::npos) {
            ++tab_rows;
            ++cur_row;
            int col = 1;
            size_t p = 0;
            while (p <= line.size()) {
                size_t t = line.find('\t', p);
                if (t == std::string::npos) t = line.size();
                std::string val = clean_spaces(line.substr(p, t - p));
                if (!val.empty()) {
                    cur_sheet.cells[cur_row][col] = val;
                    if (cur_row > cur_sheet.max_row) cur_sheet.max_row = cur_row;
                    if (col > cur_sheet.max_col) cur_sheet.max_col = col;
                }
                ++col;
                p = t + 1;
                if (t == line.size()) break;
            }
        }
    }
    if (!cur_sheet.cells.empty()) table_sheets.push_back(std::move(cur_sheet));

    if (tab_rows >= 3 && !table_sheets.empty()) {
        auto attempt = parse_sheets_internal(table_sheets, kind, filename);
        if (attempt.ok && attempt.groups_count > 0 && attempt.items_count > 0) {
            return attempt;
        }
        vpare_free_result(&attempt);
    }

    // 2. Line-by-line / page-grouped PDF scan parser (matches Physics & IFMiB per-group scan PDFs!)
    AcademicContext ctx = detect_academic_context(filename, table_sheets);
    std::string active_group;
    std::string active_course;
    ParsedDate active_date;
    int active_day_idx = 0;
    int warnings = 0;

    if (kind == VPARE_IMPORT_SCHEDULE) {
        std::map<std::string, ScheduleGroup> groups;
        for (const auto& raw_line : lines) {
            if (raw_line == "===TABLE_START===" || raw_line == "===TABLE_END===") continue;
            std::string line = clean_spaces(raw_line);
            if (line.empty() || line == "===PAGE_BREAK===" || is_footer_or_junk(line)) continue;

            std::string g = extract_first_group_in_text(line);
            if (!g.empty() && line.size() <= 48) {
                active_group = g;
                continue;
            }
            int wd = parse_weekday_index(utf8_lower(line));
            if (wd >= 1 && wd <= 6 && line.size() <= 30) {
                active_day_idx = wd;
                continue;
            }
            auto pt = parse_time_range(line);
            if (pt.valid && !active_group.empty() && active_day_idx >= 1 && active_day_idx <= 6) {
                std::string body = line;
                body.erase(pt.match_start, pt.match_end - pt.match_start);
                body = clean_spaces(body);
                auto lessons = parse_schedule_cell(body, pt.display);
                auto& grp = groups[active_group];
                if (grp.id.empty()) {
                    grp.id = active_group;
                    grp.group = active_group;
                    grp.short_group = active_group;
                }
                auto& day = grp.days[active_day_idx];
                day.day_index = active_day_idx;
                day.day_name = weekday_name_ru(active_day_idx);
                for (auto& l : lessons) day.lessons.push_back(std::move(l));
            }
        }
        int gcnt = 0, icnt = 0;
        std::string json = serialize_schedule_json(filename, ctx, groups, gcnt, icnt);
        if (gcnt == 0 || icnt == 0) return make_error("Could not extract schedule rows from PDF text");
        return make_success(json, gcnt, icnt, warnings);
    }

    // Session (Exams / Credits) line-by-line parser for PDFs & scans
    std::map<std::string, SessionGroup> groups;
    for (const auto& raw_line : lines) {
        if (raw_line == "===PAGE_BREAK===" || raw_line == "\f") {
            active_date = {};
            continue;
        }
        if (raw_line == "===TABLE_START===" || raw_line == "===TABLE_END===") continue;
        std::string line = clean_spaces(raw_line);
        if (line.empty() || is_footer_or_junk(line)) continue;
        std::string low = utf8_lower(line);

        // Detect course header
        if (contains_ci(low, "курс") && line.size() <= 40) {
            active_course = line;
        }

        // Detect group header or inline group on the line
        std::string found_g = extract_first_group_in_text(line);
        if (!found_g.empty()) {
            active_group = found_g;
            if (line.size() <= 48 && !parse_date_string(line, ctx).valid && !parse_time_range(line).valid) {
                continue;
            }
        }

        ParsedDate line_date = parse_date_string(line, ctx);
        if (line_date.valid) {
            active_date = line_date;
            if (line.size() <= 32 && !parse_time_range(line).valid) {
                continue;
            }
        }

        auto pt = parse_time_range(line);
        if ((pt.valid || line_date.valid) && !active_group.empty()) {
            std::string cleaned = line;
            if (!found_g.empty()) {
                size_t gp = cleaned.find(found_g);
                if (gp != std::string::npos && gp < 20) cleaned.erase(gp, found_g.size());
            }
            if (line_date.valid) {
                for (size_t di = 0; di + 4 < cleaned.size() && di < 24; ++di) {
                    if (std::isdigit(static_cast<unsigned char>(cleaned[di]))) {
                        size_t dj = di;
                        while (dj < cleaned.size() && (std::isdigit(static_cast<unsigned char>(cleaned[dj])) || cleaned[dj] == '.' || cleaned[dj] == '/')) ++dj;
                        if (dj - di >= 5 && dj - di <= 10) {
                            auto check_d = parse_date_string(cleaned.substr(di, dj - di), ctx);
                            if (check_d.valid) {
                                cleaned.erase(di, dj - di);
                                break;
                            }
                        }
                    }
                }
            }
            auto events = parse_session_cell(clean_spaces(cleaned), active_date, "", kind);
            auto& grp = groups[active_group];
            if (grp.id.empty()) {
                grp.id = active_group;
                grp.group = active_group;
                grp.course = active_course;
            }
            for (auto& ev : events) {
                bool dup = false;
                for (const auto& ex : grp.events) {
                    if (ex.date == ev.date && ex.time_start == ev.time_start && ex.subject == ev.subject) {
                        dup = true;
                        break;
                    }
                }
                if (!dup) grp.events.push_back(std::move(ev));
            }
        }
    }

    int gcnt = 0, icnt = 0;
    std::string json = serialize_session_json(kind, filename, ctx, groups, gcnt, icnt);
    if (gcnt == 0 || icnt == 0) {
        return make_error("Could not extract exam/credit entries from PDF text");
    }
    return make_success(json, gcnt, icnt, warnings);
}

// ============================================================================
// Pure-C++20 Pixel Table Grid Reconstructor (Windows + macOS < 26 fallback)
// Detects horizontal/vertical ruled lines on 8-bit grayscale scan images,
// partitions into individual tables, and maps OCR word boxes into exact cells.
// ============================================================================

struct HSeg {
    int y = 0;
    int x1 = 0;
    int x2 = 0;
};

struct DetectedTable {
    int x1 = 0, x2 = 0;
    int y1 = 0, y2 = 0;
    std::vector<int> h_lines;
    std::vector<int> v_lines;
};

struct OcrItem {
    float x = 0, y = 0, w = 0, h = 0;
    float cx = 0, cy = 0;
    std::string text;
};

static std::string join_ocr_items_as_lines(std::vector<OcrItem> items) {
    if (items.empty()) return {};
    std::sort(items.begin(), items.end(), [](const OcrItem& a, const OcrItem& b) { return finite_less(a.cy, b.cy); });
    std::vector<std::vector<OcrItem>> rows;
    for (const auto& it : items) {
        if (!rows.empty()) {
            const auto& anchor = rows.back().front();
            float tol = std::max(anchor.h, it.h) * 0.65f;
            if (std::fabs(it.cy - anchor.cy) <= tol) {
                rows.back().push_back(it);
                continue;
            }
        }
        rows.push_back({it});
    }
    std::string out;
    for (size_t ri = 0; ri < rows.size(); ++ri) {
        auto& row = rows[ri];
        std::sort(row.begin(), row.end(), [](const OcrItem& a, const OcrItem& b) { return finite_less(a.x, b.x); });
        if (ri > 0) out.push_back('\n');
        for (size_t wi = 0; wi < row.size(); ++wi) {
            if (wi > 0) out.push_back(' ');
            out += row[wi].text;
        }
    }
    return out;
}

static std::string reconstruct_grid_page_internal(
    const uint8_t* gray,
    size_t gray_len,
    int width,
    int height,
    const VpareOcrBox* boxes,
    size_t box_count
) {
    std::vector<OcrItem> items;
    items.reserve(box_count);
    for (size_t i = 0; i < box_count; ++i) {
        if (!boxes[i].text_utf8 || !*boxes[i].text_utf8) continue;
        if (!std::isfinite(boxes[i].x) || !std::isfinite(boxes[i].y) ||
            !std::isfinite(boxes[i].width) || !std::isfinite(boxes[i].height)) {
            continue;
        }
        std::string t = clean_spaces(boxes[i].text_utf8);
        if (t.empty()) continue;
        OcrItem it;
        it.x = std::clamp(boxes[i].x, -1.0f, 2.0f);
        it.y = std::clamp(boxes[i].y, -1.0f, 2.0f);
        it.w = std::clamp(boxes[i].width, 0.002f, 2.0f);
        it.h = std::clamp(boxes[i].height, 0.006f, 2.0f);
        it.cx = it.x + it.w * 0.5f;
        it.cy = it.y + it.h * 0.5f;
        it.text = std::move(t);
        items.push_back(std::move(it));
    }
    if (items.empty()) return {};
    constexpr int MAX_GRID_DIM = 16384;
    if (!gray || width < 100 || height < 100 || width > MAX_GRID_DIM || height > MAX_GRID_DIM) {
        return join_ocr_items_as_lines(std::move(items));
    }
    const size_t required_gray_bytes = static_cast<size_t>(width) * static_cast<size_t>(height);
    if (gray_len < required_gray_bytes) {
        return join_ocr_items_as_lines(std::move(items));
    }

    // Adaptive dark threshold from subsampled page background brightness
    uint64_t lum_sum = 0;
    uint64_t lum_cnt = 0;
    for (int y = 0; y < height; y += 8) {
        const uint8_t* row = gray + static_cast<size_t>(y) * width;
        for (int x = 0; x < width; x += 8) {
            lum_sum += row[x];
            ++lum_cnt;
        }
    }
    int mean_lum = lum_cnt > 0 ? static_cast<int>(lum_sum / lum_cnt) : 240;
    int dark_thr = std::clamp(mean_lum - 42, 110, 200);

    // 0. Automatic skew angle estimation (+/- 2.6 deg) via horizontal projection variance
    // Makes ruled-line detection 100% immune to slightly crooked scanner pages!
    const float cx0 = width * 0.5f;
    const float cy0 = height * 0.5f;
    float best_slope = 0.0f;
    {
        struct Pt { int x, y; };
        std::vector<Pt> dark_pts;
        const size_t est_pts = (static_cast<size_t>(width) / 4u) * (static_cast<size_t>(height) / 4u) / 8u;
        dark_pts.reserve(std::min<size_t>(est_pts, 512u * 1024u));
        for (int y = 4; y < height - 4; y += 3) {
            const uint8_t* row = gray + static_cast<size_t>(y) * width;
            for (int x = 4; x < width - 4; x += 4) {
                if (row[x] < dark_thr) dark_pts.push_back({x, y});
            }
        }
        if (dark_pts.size() > 200) {
            int bins = height / 2 + 4;
            std::vector<int> hist(static_cast<size_t>(bins), 0);
            double best_score = -1.0;
            for (int si = -22; si <= 22; ++si) {
                float slope = si * 0.002f; // -0.044..+0.044 rad (~ +/- 2.5 deg)
                std::fill(hist.begin(), hist.end(), 0);
                for (const auto& pt : dark_pts) {
                    int dy = static_cast<int>(pt.y - slope * (pt.x - cx0)) >> 1;
                    if (dy >= 0 && dy < bins) ++hist[static_cast<size_t>(dy)];
                }
                double score = 0.0;
                for (int c : hist) score += static_cast<double>(c) * static_cast<double>(c);
                if (score > best_score) {
                    best_score = score;
                    best_slope = slope;
                }
            }
            // Snap tiny noise to exact 0
            if (std::fabs(best_slope) < 0.0015f) best_slope = 0.0f;
        }
    }

    auto is_dark = [&](int x, int y) -> bool {
        int sx = x;
        int sy = y;
        if (best_slope != 0.0f) {
            sx = static_cast<int>(std::lround(x - best_slope * (y - cy0)));
            sy = static_cast<int>(std::lround(y + best_slope * (x - cx0)));
        }
        if (sx < 0 || sx >= width || sy < 0 || sy >= height) return false;
        return gray[static_cast<size_t>(sy) * width + sx] < dark_thr;
    };

    // 1. Detect horizontal ruled lines (dark run >= 32% of page width, tolerating 4px scan gaps)
    int min_h_len = static_cast<int>(width * 0.32);
    std::vector<HSeg> raw_h;
    for (int y = 2; y < height - 2; ++y) {
        int run_start = -1;
        int last_dark = -1;
        int gap = 0;
        for (int x = 0; x < width; ++x) {
            bool d = is_dark(x, y) || is_dark(x, y - 1) || is_dark(x, y + 1);
            if (d) {
                if (run_start < 0) run_start = x;
                last_dark = x;
                gap = 0;
            } else if (run_start >= 0) {
                if (++gap > 5) {
                    if (last_dark - run_start >= min_h_len) {
                        raw_h.push_back({y, run_start, last_dark});
                    }
                    run_start = -1;
                    gap = 0;
                }
            }
        }
        if (run_start >= 0 && last_dark - run_start >= min_h_len) {
            raw_h.push_back({y, run_start, last_dark});
        }
    }

    // Merge thick horizontal lines (within 5px vertically & overlapping X)
    std::vector<HSeg> h_segs;
    for (const auto& s : raw_h) {
        if (!h_segs.empty() && s.y - h_segs.back().y <= 5 &&
            std::min(s.x2, h_segs.back().x2) - std::max(s.x1, h_segs.back().x1) > min_h_len / 2) {
            h_segs.back().x1 = std::min(h_segs.back().x1, s.x1);
            h_segs.back().x2 = std::max(h_segs.back().x2, s.x2);
        } else {
            h_segs.push_back(s);
        }
    }

    if (h_segs.size() < 2) {
        return join_ocr_items_as_lines(std::move(items));
    }

    // Helper: check whether a vertical border connects y_top..y_bot near x
    auto has_vertical_connector = [&](int y_top, int y_bot, int x1, int x2) -> bool {
        if (y_bot <= y_top + 4) return true;
        int span = y_bot - y_top;
        int probe_xs[4] = {x1 + 1, x2 - 1, (x1 + x2) / 2, x1 + (x2 - x1) / 4};
        for (int px : probe_xs) {
            int best_hits = 0;
            for (int dx = -4; dx <= 4; ++dx) {
                int x = std::clamp(px + dx, 0, width - 1);
                int hits = 0;
                for (int y = y_top + 2; y < y_bot - 2; y += 2) {
                    if (is_dark(x, y)) ++hits;
                }
                best_hits = std::max(best_hits, hits);
            }
            if (best_hits * 2 >= static_cast<int>(span * 0.55)) return true;
        }
        return false;
    };

    // 2. Partition horizontal lines into separate tables
    std::vector<DetectedTable> tables;
    for (const auto& s : h_segs) {
        bool attach = false;
        if (!tables.empty()) {
            auto& cur = tables.back();
            int overlap = std::min(cur.x2, s.x2) - std::max(cur.x1, s.x1);
            int min_w = std::min(cur.x2 - cur.x1, s.x2 - s.x1);
            if (overlap >= static_cast<int>(min_w * 0.70) &&
                s.y - cur.y2 < static_cast<int>(height * 0.35) &&
                has_vertical_connector(cur.y2, s.y, std::max(cur.x1, s.x1), std::min(cur.x2, s.x2))) {
                attach = true;
            }
        }
        if (attach) {
            auto& cur = tables.back();
            cur.x1 = std::min(cur.x1, s.x1);
            cur.x2 = std::max(cur.x2, s.x2);
            cur.y2 = s.y;
            cur.h_lines.push_back(s.y);
        } else {
            DetectedTable t;
            t.x1 = s.x1; t.x2 = s.x2;
            t.y1 = s.y; t.y2 = s.y;
            t.h_lines.push_back(s.y);
            tables.push_back(std::move(t));
        }
    }

    // Keep valid tables (>= 3 horizontal lines => >= 2 rows) and detect vertical column lines inside each
    std::vector<DetectedTable> valid_tables;
    for (auto& t : tables) {
        if (t.h_lines.size() < 3 || t.y2 - t.y1 < 24) continue;
        int th = t.y2 - t.y1;
        std::vector<int> raw_v;
        for (int x = std::max(1, t.x1 - 3); x <= std::min(width - 2, t.x2 + 3); ++x) {
            int dark_px = 0;
            for (int y = t.y1; y <= t.y2; ++y) {
                if (is_dark(x, y) || is_dark(x - 1, y) || is_dark(x + 1, y)) ++dark_px;
            }
            if (dark_px >= static_cast<int>(th * 0.55)) {
                raw_v.push_back(x);
            }
        }
        // Cluster adjacent x into vertical grid lines
        for (int x : raw_v) {
            if (t.v_lines.empty() || x - t.v_lines.back() > 8) {
                t.v_lines.push_back(x);
            }
        }
        if (t.v_lines.empty() || t.v_lines.front() - t.x1 > 12) t.v_lines.insert(t.v_lines.begin(), t.x1);
        if (t.x2 - t.v_lines.back() > 12) t.v_lines.push_back(t.x2);
        if (t.v_lines.size() >= 3) {
            valid_tables.push_back(std::move(t));
        }
    }

    if (valid_tables.empty()) {
        return join_ocr_items_as_lines(std::move(items));
    }

    // 3. Assign every OCR item either to a table cell or to outside-table vertical regions
    struct PageBlock {
        float y_top = 0.0f;
        bool is_table = false;
        std::string content;
    };
    std::vector<PageBlock> blocks;

    std::vector<bool> used(items.size(), false);
    float fw = static_cast<float>(width);
    float fh = static_cast<float>(height);

    for (const auto& t : valid_tables) {
        float tx1 = (t.x1 - 4) / fw, tx2 = (t.x2 + 4) / fw;
        float ty1 = t.y1 / fh, ty2 = (t.y2 + 2) / fh;
        size_t nrows = t.h_lines.size() - 1;
        size_t ncols = t.v_lines.size() - 1;
        std::vector<std::vector<std::vector<OcrItem>>> grid(nrows, std::vector<std::vector<OcrItem>>(ncols));

        // If the table's top border line was light/missed by scan thresholding, check a narrow band
        // immediately above t.y1 for a header row containing group codes or "Дата"/"Дни" aligned to t.v_lines.
        int header_band_px = std::max(28, std::min(75, (t.y2 - t.y1) / std::max<int>(4, static_cast<int>(nrows))));
        float hdr_y_min = std::max(0.0f, (t.y1 - header_band_px) / fh);
        std::vector<size_t> hdr_candidates;
        int hdr_group_hits = 0;
        for (size_t i = 0; i < items.size(); ++i) {
            if (used[i]) continue;
            const auto& it = items[i];
            float raw_px = it.cx * fw;
            float raw_py = it.cy * fh;
            int px = static_cast<int>(std::lround(raw_px + best_slope * (raw_py - cy0)));
            int py = static_cast<int>(std::lround(raw_py - best_slope * (raw_px - cx0)));
            float dcx = px / fw;
            float dcy = py / fh;
            if (dcx >= tx1 && dcx <= tx2 && dcy >= hdr_y_min && dcy < ty1) {
                hdr_candidates.push_back(i);
                std::string gclean;
                if (is_kfu_group_header(it.text, gclean)) ++hdr_group_hits;
            }
        }
        std::vector<std::vector<OcrItem>> synth_hdr_row;
        if (hdr_group_hits >= 2) {
            synth_hdr_row.resize(ncols);
            for (size_t idx : hdr_candidates) {
                const auto& it = items[idx];
                float raw_px = it.cx * fw;
                float raw_py = it.cy * fh;
                int px = static_cast<int>(std::lround(raw_px + best_slope * (raw_py - cy0)));
                size_t c = (px < t.v_lines[0]) ? 0 : (ncols - 1);
                for (size_t ci = 0; ci < ncols; ++ci) {
                    if (px >= t.v_lines[ci] - 3 && px <= t.v_lines[ci + 1] + 3) { c = ci; break; }
                }
                synth_hdr_row[c].push_back(it);
                used[idx] = true;
            }
            ty1 = hdr_y_min;
        }

        for (size_t i = 0; i < items.size(); ++i) {
            if (used[i]) continue;
            const auto& it = items[i];
            float raw_px = it.cx * fw;
            float raw_py = it.cy * fh;
            int px = static_cast<int>(std::lround(raw_px + best_slope * (raw_py - cy0)));
            int py = static_cast<int>(std::lround(raw_py - best_slope * (raw_px - cx0)));
            float dcx = px / fw;
            float dcy = py / fh;
            if (dcx >= tx1 && dcx <= tx2 && dcy >= ty1 && dcy <= ty2) {
                size_t r = (py < t.h_lines[0]) ? 0 : (nrows - 1);
                for (size_t ri = 0; ri < nrows; ++ri) {
                    if (py >= t.h_lines[ri] - 3 && py <= t.h_lines[ri + 1] + 3) { r = ri; break; }
                }
                size_t c = (px < t.v_lines[0]) ? 0 : (ncols - 1);
                for (size_t ci = 0; ci < ncols; ++ci) {
                    if (px >= t.v_lines[ci] - 3 && px <= t.v_lines[ci + 1] + 3) { c = ci; break; }
                }
                grid[r][c].push_back(it);
                used[i] = true;
            }
        }

        // Chemistry and geology publish six-column lists with vertically merged
        // group cells. Only spread a single identifier between visible borders.
        // A missing OCR label or an ambiguous span must not inherit a neighbour.
        if (ncols == 6 && t.v_lines[1] - t.v_lines[0] > 24) {
            const int x0 = t.v_lines[0] + 6;
            const int x1 = t.v_lines[1] - 6;
            auto has_border = [&](int y) {
                int ink = 0;
                for (int x = x0; x < x1; ++x) {
                    for (int dy = -3; dy <= 3; ++dy) {
                        if (is_dark(x, y + dy)) { ++ink; break; }
                    }
                }
                return ink * 2 >= x1 - x0;
            };
            size_t first = 0;
            for (size_t end = 1; end <= nrows; ++end) {
                if (!has_border(t.h_lines[end])) continue;
                if (end - first >= 2 && end - first <= 6 && has_border(t.h_lines[first])) {
                    size_t label = end, count = 0;
                    for (size_t i = first; i < end; ++i) {
                        if (!grid[i][0].empty()) { label = i; ++count; }
                    }
                    if (count == 1 && grid[label][0].size() == 1) {
                        const auto& text = grid[label][0][0].text;
                        if (text.starts_with("03-") || text.starts_with("07-")) {
                            for (size_t i = first; i < end; ++i) {
                                if (i != label) grid[i][0] = grid[label][0];
                            }
                        }
                    }
                }
                first = end;
            }
        }

        std::string tbl_text = "===TABLE_START===\n";
        if (!synth_hdr_row.empty()) {
            std::string hline;
            for (size_t c = 0; c < ncols; ++c) {
                if (c > 0) hline.push_back('\t');
                if (!synth_hdr_row[c].empty()) {
                    hline += clean_spaces(join_ocr_items_as_lines(std::move(synth_hdr_row[c])), false);
                }
            }
            tbl_text += hline + "\n";
        }
        for (size_t r = 0; r < nrows; ++r) {
            bool any = false;
            std::string row_line;
            for (size_t c = 0; c < ncols; ++c) {
                if (c > 0) row_line.push_back('\t');
                if (!grid[r][c].empty()) {
                    std::string cell_txt = clean_spaces(join_ocr_items_as_lines(std::move(grid[r][c])), false);
                    if (!cell_txt.empty()) {
                        row_line += cell_txt;
                        any = true;
                    }
                }
            }
            if (any) {
                tbl_text += row_line + "\n";
            }
        }
        tbl_text += "===TABLE_END===";
        blocks.push_back({ty1, true, std::move(tbl_text)});
    }

    // Group remaining outside-table OCR items into visual text lines with their Y position
    std::vector<OcrItem> outside;
    for (size_t i = 0; i < items.size(); ++i) {
        if (!used[i]) outside.push_back(items[i]);
    }
    std::sort(outside.begin(), outside.end(), [](const OcrItem& a, const OcrItem& b) { return finite_less(a.cy, b.cy); });
    std::vector<std::vector<OcrItem>> out_rows;
    for (const auto& it : outside) {
        if (!out_rows.empty()) {
            const auto& anchor = out_rows.back().front();
            if (std::fabs(it.cy - anchor.cy) <= std::max(anchor.h, it.h) * 0.65f) {
                out_rows.back().push_back(it);
                continue;
            }
        }
        out_rows.push_back({it});
    }
    for (auto& row : out_rows) {
        std::sort(row.begin(), row.end(), [](const OcrItem& a, const OcrItem& b) { return finite_less(a.x, b.x); });
        std::string line;
        float min_y = row.front().y;
        for (size_t i = 0; i < row.size(); ++i) {
            if (i > 0) line.push_back(' ');
            line += row[i].text;
            min_y = std::min(min_y, row[i].y);
        }
        if (!line.empty()) {
            blocks.push_back({min_y, false, std::move(line)});
        }
    }

    std::sort(blocks.begin(), blocks.end(), [](const PageBlock& a, const PageBlock& b) {
        return finite_less(a.y_top, b.y_top);
    });

    std::string final_out;
    for (size_t i = 0; i < blocks.size(); ++i) {
        if (i > 0) final_out.push_back('\n');
        final_out += blocks[i].content;
    }
    return final_out;
}

} // namespace vpare

// ============================================================================
// C API Exports
// ============================================================================

extern "C" {

VPARE_API VpareParseResult vpare_parse_xlsx_bytes(
    const uint8_t* data,
    size_t size,
    VpareImportKind kind,
    const char* filename_utf8
) {
    try {
        if (!data || size == 0) return vpare::make_error("Empty input buffer");
        if (size > 64u * 1024u * 1024u) return vpare::make_error("Input file exceeds 64 MB limit");
        std::vector<vpare::SheetTable> sheets;
        std::string err;
        if (!vpare::load_xlsx_sheets(data, size, sheets, err)) {
            return vpare::make_error(err);
        }
        std::string fname = filename_utf8 ? filename_utf8 : "imported.xlsx";
        return vpare::parse_sheets_internal(sheets, kind, fname);
    } catch (const std::exception& ex) {
        return vpare::make_error(std::string("Native parser exception: ") + ex.what());
    } catch (...) {
        return vpare::make_error("Native parser unknown exception");
    }
}

VPARE_API VpareParseResult vpare_parse_xlsx_file(
    const char* path_utf8,
    VpareImportKind kind
) {
    try {
        if (!path_utf8 || !*path_utf8) return vpare::make_error("Empty file path");
        std::vector<uint8_t> buf;
#ifdef _WIN32
        int wlen = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path_utf8, -1, nullptr, 0);
        if (wlen <= 0) return vpare::make_error("Invalid UTF-8 file path");
        std::wstring wpath(static_cast<size_t>(wlen), L'\0');
        if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path_utf8, -1, wpath.data(), wlen) <= 0) {
            return vpare::make_error("Failed to convert UTF-8 file path");
        }
        FILE* fp = nullptr;
#ifdef _MSC_VER
        if (_wfopen_s(&fp, wpath.c_str(), L"rb") != 0 || !fp) {
            return vpare::make_error("Failed to open file");
        }
#else
        fp = _wfopen(wpath.c_str(), L"rb");
        if (!fp) return vpare::make_error("Failed to open file");
#endif
        struct FileGuard {
            FILE* f;
            ~FileGuard() { if (f) std::fclose(f); }
        } guard{fp};
        if (_fseeki64(fp, 0, SEEK_END) != 0) return vpare::make_error("Failed to seek file");
        __int64 sz = _ftelli64(fp);
        if (sz <= 0 || sz > 64 * 1024 * 1024) return vpare::make_error("Invalid file size");
        if (_fseeki64(fp, 0, SEEK_SET) != 0) return vpare::make_error("Failed to seek file");
        buf.resize(static_cast<size_t>(sz));
        if (std::fread(buf.data(), 1, buf.size(), fp) != buf.size()) {
            return vpare::make_error("Failed to read file");
        }
#else
        std::ifstream ifs(path_utf8, std::ios::binary | std::ios::ate);
        if (!ifs) return vpare::make_error("Failed to open file");
        std::streamsize sz = ifs.tellg();
        if (sz <= 0 || sz > 64 * 1024 * 1024) return vpare::make_error("Invalid file size");
        ifs.seekg(0, std::ios::beg);
        buf.resize(static_cast<size_t>(sz));
        if (!ifs.read(reinterpret_cast<char*>(buf.data()), sz)) {
            return vpare::make_error("Failed to read file");
        }
#endif
        std::string path_str(path_utf8);
        size_t slash = path_str.find_last_of("/\\");
        std::string fname = (slash == std::string::npos) ? path_str : path_str.substr(slash + 1);
        return vpare_parse_xlsx_bytes(buf.data(), buf.size(), kind, fname.c_str());
    } catch (const std::exception& ex) {
        return vpare::make_error(std::string("Native parser exception: ") + ex.what());
    } catch (...) {
        return vpare::make_error("Native parser unknown exception");
    }
}

VPARE_API VpareParseResult vpare_parse_text_payload(
    const char* payload_utf8,
    size_t size,
    VpareImportKind kind,
    const char* filename_utf8
) {
    try {
        if (!payload_utf8 || size == 0) return vpare::make_error("Empty text payload");
        if (size > 32u * 1024u * 1024u) return vpare::make_error("Text payload exceeds 32 MB limit");
        std::string payload(payload_utf8, size);
        std::string fname = filename_utf8 ? filename_utf8 : "imported.pdf";
        return vpare::parse_text_lines_internal(payload, kind, fname);
    } catch (const std::exception& ex) {
        return vpare::make_error(std::string("Native parser exception: ") + ex.what());
    } catch (...) {
        return vpare::make_error("Native parser unknown exception");
    }
}

VPARE_API char* vpare_reconstruct_grid_page(
    const uint8_t* gray_pixels,
    size_t gray_len,
    int32_t width,
    int32_t height,
    const VpareOcrBox* boxes,
    size_t box_count
) {
    try {
        if (!boxes || box_count == 0 || box_count > 100000u) return nullptr;
        std::string out = vpare::reconstruct_grid_page_internal(gray_pixels, gray_len, width, height, boxes, box_count);
        if (out.size() == std::numeric_limits<size_t>::max()) return nullptr;
        char* buf = static_cast<char*>(std::malloc(out.size() + 1));
        if (!buf) return nullptr;
        std::memcpy(buf, out.data(), out.size());
        buf[out.size()] = '\0';
        return buf;
    } catch (...) {
        return nullptr;
    }
}

VPARE_API void vpare_free_string(char* str) {
    if (str) std::free(str);
}

VPARE_API void vpare_free_result(VpareParseResult* result) {
    if (!result) return;
    if (result->json_utf8) {
        std::free(result->json_utf8);
        result->json_utf8 = nullptr;
    }
    if (result->error_utf8) {
        std::free(result->error_utf8);
        result->error_utf8 = nullptr;
    }
    result->json_len = 0;
    result->ok = 0;
}

VPARE_API const char* vpare_parser_version(void) {
    return "1.0.0";
}

} // extern "C"
