// SPDX-License-Identifier: GPL-3.0-or-later

#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <vector>

#include "rust/cxx.h"

namespace anduinos_torrent {

struct FfiTorrentSummary;
struct FfiTorrentDetails;
struct FfiTorrentPreview;
struct FfiEngineEvent;
struct FfiProxyConfig;
struct FfiSessionConfig;

class LibtorrentSession {
public:
    explicit LibtorrentSession(std::string resume_dir, const FfiSessionConfig& config);
    ~LibtorrentSession();

    LibtorrentSession(const LibtorrentSession&) = delete;
    LibtorrentSession& operator=(const LibtorrentSession&) = delete;

    void apply_global_limits(int32_t download_bytes_per_sec, int32_t upload_bytes_per_sec);
    void apply_proxy(const FfiProxyConfig& proxy);

    rust::String add_magnet(
        rust::Str magnet_uri,
        rust::Str save_path,
        bool start_paused,
        bool auto_seed
    );

    rust::String add_torrent_file(
        rust::Str torrent_path,
        rust::Str save_path,
        rust::Slice<const uint8_t> file_priorities,
        bool start_paused,
        bool auto_seed
    );

    void pause_torrent(rust::Str info_hash);
    void resume_torrent(rust::Str info_hash);
    void force_recheck(rust::Str info_hash);
    void force_reannounce(rust::Str info_hash);
    void redownload_torrent(rust::Str info_hash);
    void remove_torrent(rust::Str info_hash, bool delete_files);

    void set_torrent_limits(rust::Str info_hash, int32_t download_bytes_per_sec, int32_t upload_bytes_per_sec);
    void set_file_priority(rust::Str info_hash, int32_t file_index, uint8_t priority);
    void add_tracker(rust::Str info_hash, rust::Str url, int32_t tier);
    void remove_tracker(rust::Str info_hash, rust::Str url);

    rust::Vec<FfiEngineEvent> poll_events();
    rust::Vec<FfiTorrentSummary> list_torrents();
    FfiTorrentDetails get_torrent_details(rust::Str info_hash);

    void save_resume_data_periodic();
    void shutdown();

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

std::unique_ptr<LibtorrentSession> create_session(rust::Str resume_dir, const FfiSessionConfig& config);
FfiTorrentPreview inspect_torrent_file(rust::Str torrent_path);
FfiTorrentPreview inspect_magnet_uri(rust::Str magnet_uri);

} // namespace anduinos_torrent
