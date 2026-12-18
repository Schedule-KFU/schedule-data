#pragma once
// Self-contained RFC 1951 raw DEFLATE inflater + ZIP archive reader in C++20.
// Zero external dependencies (works identically on iOS, macOS, Android NDK, Windows, Linux).

#include <algorithm>
#include <array>
#include <cstdint>
#include <cstring>
#include <string>
#include <unordered_map>
#include <vector>

namespace vpare::zip {

constexpr std::array<uint32_t, 256> make_crc32_table() {
    std::array<uint32_t, 256> tbl{};
    for (uint32_t i = 0; i < 256; ++i) {
        uint32_t c = i;
        for (int k = 0; k < 8; ++k) {
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        }
        tbl[i] = c;
    }
    return tbl;
}

inline uint32_t compute_crc32(const uint8_t* data, size_t len) {
    static constexpr auto TABLE = make_crc32_table();
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i) {
        crc = TABLE[(crc ^ data[i]) & 0xFFu] ^ (crc >> 8);
    }
    return crc ^ 0xFFFFFFFFu;
}

struct BitReader {
    const uint8_t* data = nullptr;
    size_t size = 0;
    size_t byte_pos = 0;
    uint32_t bit_buf = 0;
    int bit_count = 0;

    bool ensure(int n) {
        while (bit_count < n) {
            if (byte_pos >= size) return false;
            bit_buf |= static_cast<uint32_t>(data[byte_pos++]) << bit_count;
            bit_count += 8;
        }
        return true;
    }

    bool read_bits(int n, uint32_t& out) {
        if (n == 0) { out = 0; return true; }
        if (!ensure(n)) return false;
        out = bit_buf & ((1u << n) - 1u);
        bit_buf >>= n;
        bit_count -= n;
        return true;
    }

    void align_byte() {
        int drop = bit_count & 7;
        bit_buf >>= drop;
        bit_count -= drop;
    }

    bool read_aligned_bytes(uint8_t* dst, size_t len) {
        align_byte();
        while (len > 0 && bit_count >= 8) {
            *dst++ = static_cast<uint8_t>(bit_buf & 0xFFu);
            bit_buf >>= 8;
            bit_count -= 8;
            --len;
        }
        if (byte_pos + len > size) return false;
        if (len > 0) {
            std::memcpy(dst, data + byte_pos, len);
            byte_pos += len;
        }
        return true;
    }
};

struct HuffmanTable {
    static constexpr int MAX_BITS = 15;
    int counts[MAX_BITS + 1]{};
    int symbols[320]{};
    int max_len = 0;

    bool build(const uint8_t* lengths, int num_syms) {
        std::memset(counts, 0, sizeof(counts));
        max_len = 0;
        for (int i = 0; i < num_syms; ++i) {
            if (lengths[i] > MAX_BITS) return false;
            counts[lengths[i]]++;
            if (lengths[i] > max_len) max_len = lengths[i];
        }
        if (max_len == 0) return true;

        int left = 1;
        for (int len = 1; len <= MAX_BITS; ++len) {
            left <<= 1;
            left -= counts[len];
            if (left < 0) return false;
        }

        int offsets[MAX_BITS + 1]{};
        for (int len = 1; len < MAX_BITS; ++len) {
            offsets[len + 1] = offsets[len] + counts[len];
        }
        for (int sym = 0; sym < num_syms; ++sym) {
            if (lengths[sym] != 0) {
                symbols[offsets[lengths[sym]]++] = sym;
            }
        }
        return true;
    }

    bool decode(BitReader& br, int& out_sym) const {
        int code = 0;
        int first = 0;
        int index = 0;
        for (int len = 1; len <= max_len; ++len) {
            uint32_t bit = 0;
            if (!br.read_bits(1, bit)) return false;
            code |= static_cast<int>(bit);
            int count = counts[len];
            if (code - count < first) {
                out_sym = symbols[index + (code - first)];
                return true;
            }
            index += count;
            first = (first + count) << 1;
            code <<= 1;
        }
        return false;
    }
};

inline bool inflate_raw(const uint8_t* src, size_t src_len, std::string& out, size_t max_output_bytes = 32u * 1024u * 1024u) {
    static constexpr int LEN_BASE[29] = {
        3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,115,131,163,195,227,258
    };
    static constexpr int LEN_EXTRA[29] = {
        0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,4,5,5,5,5,0
    };
    static constexpr int DIST_BASE[30] = {
        1,2,3,4,5,7,9,13,17,25,33,49,65,97,129,193,257,385,513,769,
        1025,1537,2049,3073,4097,6145,8193,12289,16385,24577
    };
    static constexpr int DIST_EXTRA[30] = {
        0,0,0,0,1,1,2,2,3,3,4,4,5,5,6,6,7,7,8,8,9,9,10,10,11,11,12,12,13,13
    };
    static constexpr int ORDER[19] = {
        16,17,18,0,8,7,9,6,10,5,11,4,12,3,13,2,14,1,15
    };

    BitReader br{src, src_len};
    out.clear();

    HuffmanTable litlen_tbl;
    HuffmanTable dist_tbl;

    uint32_t bfinal = 0;
    do {
        uint32_t btype = 0;
        if (!br.read_bits(1, bfinal) || !br.read_bits(2, btype)) return false;

        if (btype == 0) {
            uint8_t hdr[4];
            if (!br.read_aligned_bytes(hdr, 4)) return false;
            uint16_t len = static_cast<uint16_t>(hdr[0] | (hdr[1] << 8));
            uint16_t nlen = static_cast<uint16_t>(hdr[2] | (hdr[3] << 8));
            if (static_cast<uint16_t>(len ^ 0xFFFFu) != nlen) return false;
            if (out.size() + len > max_output_bytes) return false;
            size_t old_sz = out.size();
            out.resize(old_sz + len);
            if (!br.read_aligned_bytes(reinterpret_cast<uint8_t*>(out.data() + old_sz), len)) return false;
        } else if (btype == 1 || btype == 2) {
            if (btype == 1) {
                uint8_t ll[288];
                for (int i = 0; i <= 143; ++i) ll[i] = 8;
                for (int i = 144; i <= 255; ++i) ll[i] = 9;
                for (int i = 256; i <= 279; ++i) ll[i] = 7;
                for (int i = 280; i <= 287; ++i) ll[i] = 8;
                uint8_t dl[32];
                for (int i = 0; i < 32; ++i) dl[i] = 5;
                if (!litlen_tbl.build(ll, 288) || !dist_tbl.build(dl, 32)) return false;
            } else {
                uint32_t hlit = 0, hdist = 0, hclen = 0;
                if (!br.read_bits(5, hlit) || !br.read_bits(5, hdist) || !br.read_bits(4, hclen)) return false;
                int nlit = static_cast<int>(hlit) + 257;
                int ndist = static_cast<int>(hdist) + 1;
                int nclen = static_cast<int>(hclen) + 4;
                if (nlit > 286 || ndist > 30) return false;

                uint8_t clens[19]{};
                for (int i = 0; i < nclen; ++i) {
                    uint32_t v = 0;
                    if (!br.read_bits(3, v)) return false;
                    clens[ORDER[i]] = static_cast<uint8_t>(v);
                }
                HuffmanTable code_tbl;
                if (!code_tbl.build(clens, 19)) return false;

                uint8_t lens[320]{};
                int total = nlit + ndist;
                int idx = 0;
                while (idx < total) {
                    int sym = 0;
                    if (!code_tbl.decode(br, sym)) return false;
                    if (sym < 16) {
                        lens[idx++] = static_cast<uint8_t>(sym);
                    } else if (sym == 16) {
                        if (idx == 0) return false;
                        uint32_t rep = 0;
                        if (!br.read_bits(2, rep)) return false;
                        int count = static_cast<int>(rep) + 3;
                        uint8_t prev = lens[idx - 1];
                        if (idx + count > total) return false;
                        for (int k = 0; k < count; ++k) lens[idx++] = prev;
                    } else if (sym == 17) {
                        uint32_t rep = 0;
                        if (!br.read_bits(3, rep)) return false;
                        int count = static_cast<int>(rep) + 3;
                        if (idx + count > total) return false;
                        for (int k = 0; k < count; ++k) lens[idx++] = 0;
                    } else if (sym == 18) {
                        uint32_t rep = 0;
                        if (!br.read_bits(7, rep)) return false;
                        int count = static_cast<int>(rep) + 11;
                        if (idx + count > total) return false;
                        for (int k = 0; k < count; ++k) lens[idx++] = 0;
                    } else {
                        return false;
                    }
                }
                if (!litlen_tbl.build(lens, nlit) || !dist_tbl.build(lens + nlit, ndist)) return false;
            }

            while (true) {
                int sym = 0;
                if (!litlen_tbl.decode(br, sym)) return false;
                if (sym < 256) {
                    if (out.size() + 1 > max_output_bytes) return false;
                    out.push_back(static_cast<char>(sym));
                } else if (sym == 256) {
                    break;
                } else {
                    int len_idx = sym - 257;
                    if (len_idx < 0 || len_idx >= 29) return false;
                    uint32_t extra = 0;
                    if (!br.read_bits(LEN_EXTRA[len_idx], extra)) return false;
                    size_t length = static_cast<size_t>(LEN_BASE[len_idx]) + extra;

                    int dsym = 0;
                    if (!dist_tbl.decode(br, dsym)) return false;
                    if (dsym < 0 || dsym >= 30) return false;
                    uint32_t dextra = 0;
                    if (!br.read_bits(DIST_EXTRA[dsym], dextra)) return false;
                    size_t dist = static_cast<size_t>(DIST_BASE[dsym]) + dextra;
                    if (dist == 0 || dist > out.size()) return false;
                    if (length > max_output_bytes || out.size() > max_output_bytes - length) return false;

                    size_t start = out.size() - dist;
                    for (size_t k = 0; k < length; ++k) {
                        out.push_back(out[start + k]);
                    }
                }
            }
        } else {
            return false;
        }
    } while (!bfinal);

    return true;
}

struct ZipEntry {
    uint16_t method = 0;
    uint32_t crc32 = 0;
    uint32_t comp_size = 0;
    uint32_t uncomp_size = 0;
    uint32_t local_header_offset = 0;
};

class ZipArchive {
public:
    static constexpr size_t MAX_ENTRY_DECOMPRESSED_BYTES = 32u * 1024u * 1024u;
    static constexpr size_t MAX_TOTAL_DECOMPRESSED_BYTES = 64u * 1024u * 1024u;

    bool open(const uint8_t* data, size_t size) {
        data_ = data;
        size_ = size;
        entries_.clear();
        total_decompressed_bytes_ = 0;
        if (!data || size < 22) return false;

        // Locate End of Central Directory (EOCD) signature 0x06054b50
        size_t min_pos = size > 65557 ? size - 65557 : 0;
        size_t eocd = size;
        for (size_t pos = size - 22;; --pos) {
            if (read_u32(pos) == 0x06054b50u) {
                eocd = pos;
                break;
            }
            if (pos == min_pos) break;
        }
        if (eocd == size) return false;

        uint16_t total_entries = read_u16(eocd + 10);
        size_t cd_size = static_cast<size_t>(read_u32(eocd + 12));
        size_t cd_offset = static_cast<size_t>(read_u32(eocd + 16));
        if (cd_offset > size || cd_size > size - cd_offset) return false;

        size_t pos = cd_offset;
        size_t cd_end = cd_offset + cd_size;
        for (uint16_t i = 0; i < total_entries && pos <= cd_end && (cd_end - pos) >= 46; ++i) {
            if (read_u32(pos) != 0x02014b50u) break;
            uint16_t method = read_u16(pos + 10);
            uint32_t crc32 = read_u32(pos + 16);
            uint32_t comp_size = read_u32(pos + 20);
            uint32_t uncomp_size = read_u32(pos + 24);
            size_t name_len = static_cast<size_t>(read_u16(pos + 28));
            size_t extra_len = static_cast<size_t>(read_u16(pos + 30));
            size_t comment_len = static_cast<size_t>(read_u16(pos + 32));
            uint32_t local_off = read_u32(pos + 42);
            size_t tail_len = name_len + extra_len + comment_len;
            if (tail_len > (cd_end - pos - 46)) break;

            std::string name(reinterpret_cast<const char*>(data_ + pos + 46), name_len);
            // Normalize backslashes if any
            for (char& ch : name) {
                if (ch == '\\') ch = '/';
            }
            entries_[name] = ZipEntry{method, crc32, comp_size, uncomp_size, local_off};
            pos += 46 + tail_len;
        }
        return !entries_.empty();
    }

    bool has(const std::string& name) const {
        return entries_.find(name) != entries_.end();
    }

    std::vector<std::string> list_names() const {
        std::vector<std::string> out;
        out.reserve(entries_.size());
        for (const auto& kv : entries_) out.push_back(kv.first);
        return out;
    }

    bool read_entry(const std::string& name, std::string& out) const {
        out.clear();
        auto it = entries_.find(name);
        if (it == entries_.end()) return false;
        const ZipEntry& e = it->second;
        const size_t local_off = static_cast<size_t>(e.local_header_offset);
        if (size_ < 30 || local_off > size_ - 30) return false;
        if (read_u32(local_off) != 0x04034b50u) return false;

        const size_t fname_len = static_cast<size_t>(read_u16(local_off + 26));
        const size_t extra_len = static_cast<size_t>(read_u16(local_off + 28));
        const size_t header_tail = fname_len + extra_len;
        if (header_tail > size_ - 30 - local_off) return false;

        const size_t data_off = local_off + 30 + header_tail;
        const size_t comp_size = static_cast<size_t>(e.comp_size);
        if (comp_size > size_ - data_off) return false;

        if (total_decompressed_bytes_ >= MAX_TOTAL_DECOMPRESSED_BYTES) return false;
        const size_t entry_budget = std::min(
            MAX_ENTRY_DECOMPRESSED_BYTES,
            MAX_TOTAL_DECOMPRESSED_BYTES - total_decompressed_bytes_
        );

        if (e.method == 0) {
            if (comp_size > entry_budget) return false;
            out.assign(reinterpret_cast<const char*>(data_ + data_off), comp_size);
        } else if (e.method == 8) {
            // Never trust attacker-controlled uncomp_size for huge upfront allocations.
            const size_t bounded_hint = std::min<size_t>(
                4u * 1024u * 1024u,
                std::max<size_t>(4096u, comp_size <= (SIZE_MAX / 16u) ? comp_size * 16u : entry_budget)
            );
            const size_t initial_reserve = std::min(
                entry_budget,
                e.uncomp_size > 0 ? std::min<size_t>(e.uncomp_size, bounded_hint) : 4096u
            );
            out.reserve(initial_reserve);
            if (!inflate_raw(data_ + data_off, comp_size, out, entry_budget)) {
                out.clear();
                return false;
            }
        } else {
            return false;
        }

        if (out.size() != static_cast<size_t>(e.uncomp_size)) {
            out.clear();
            return false;
        }
        const uint32_t actual_crc = compute_crc32(reinterpret_cast<const uint8_t*>(out.data()), out.size());
        if (actual_crc != e.crc32) {
            out.clear();
            return false;
        }
        total_decompressed_bytes_ += out.size();
        return true;
    }

private:
    uint16_t read_u16(size_t off) const {
        return static_cast<uint16_t>(data_[off] | (static_cast<uint16_t>(data_[off + 1]) << 8));
    }
    uint32_t read_u32(size_t off) const {
        return static_cast<uint32_t>(data_[off]) |
               (static_cast<uint32_t>(data_[off + 1]) << 8) |
               (static_cast<uint32_t>(data_[off + 2]) << 16) |
               (static_cast<uint32_t>(data_[off + 3]) << 24);
    }

    const uint8_t* data_ = nullptr;
    size_t size_ = 0;
    mutable size_t total_decompressed_bytes_ = 0;
    std::unordered_map<std::string, ZipEntry> entries_;
};

} // namespace vpare::zip
