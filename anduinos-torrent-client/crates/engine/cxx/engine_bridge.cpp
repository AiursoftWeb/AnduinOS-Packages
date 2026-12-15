// SPDX-License-Identifier: GPL-3.0-or-later

#include "engine_bridge.hpp"
#include "anduinos-torrent-engine/src/bridge.rs.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <unordered_map>
#include <unordered_set>

#include <libtorrent/add_torrent_params.hpp>
#include <libtorrent/alert_types.hpp>
#include <libtorrent/announce_entry.hpp>
#include <libtorrent/bdecode.hpp>
#include <libtorrent/bencode.hpp>
#include <libtorrent/create_torrent.hpp>
#include <libtorrent/download_priority.hpp>
#include <libtorrent/error_code.hpp>
#include <libtorrent/magnet_uri.hpp>
#include <libtorrent/peer_info.hpp>
#include <libtorrent/read_resume_data.hpp>
#include <libtorrent/session.hpp>
#include <libtorrent/session_params.hpp>
#include <libtorrent/settings_pack.hpp>
#include <libtorrent/torrent_flags.hpp>
#include <libtorrent/torrent_handle.hpp>
#include <libtorrent/torrent_info.hpp>
#include <libtorrent/torrent_status.hpp>
#include <libtorrent/write_resume_data.hpp>

namespace fs = std::filesystem;

namespace anduinos_torrent {

namespace {

std::string sha1_to_hex(const lt::sha1_hash& hash) {
    static constexpr char kHex[] = "0123456789abcdef";
    std::string out;
    out.reserve(40);
    for (int i = 0; i < 20; ++i) {
        auto b = static_cast<uint8_t>(hash[i]);
        out.push_back(kHex[(b >> 4) & 0x0F]);
        out.push_back(kHex[b & 0x0F]);
    }
    return out;
}

std::string info_hash_to_hex(const lt::info_hash_t& ih) {
    return sha1_to_hex(ih.get_best());
}

std::string format_peer_flags(lt::peer_flags_t flags) {
    std::string out;
    if (flags & lt::peer_info::interesting) out += 'I';
    if (flags & lt::peer_info::choked) out += 'C';
    if (flags & lt::peer_info::remote_interested) out += 'i';
    if (flags & lt::peer_info::remote_choked) out += 'c';
    if (flags & lt::peer_info::supports_extensions) out += 'E';
    if (flags & lt::peer_info::seed) out += 'S';
    if (flags & lt::peer_info::rc4_encrypted || flags & lt::peer_info::plaintext_encrypted) out += 'P';
    if (flags & lt::peer_info::utp_socket) out += " uTP";
    return out;
}

uint8_t map_torrent_state(const lt::torrent_status& st) {
    if (st.errc) {
        return 6; // Error
    }
    const bool paused = static_cast<bool>(st.flags & lt::torrent_flags::paused);
    const bool auto_managed = static_cast<bool>(st.flags & lt::torrent_flags::auto_managed);
    if (paused && !auto_managed) {
        return 4; // Paused
    }
    if (paused && auto_managed) {
        return 5; // Queued
    }
    switch (st.state) {
        case lt::torrent_status::checking_files:
        case lt::torrent_status::checking_resume_data:
            return 0; // Checking
        case lt::torrent_status::downloading_metadata:
            return 1; // DownloadingMetadata
        case lt::torrent_status::downloading:
            return 2; // Downloading
        case lt::torrent_status::finished:
        case lt::torrent_status::seeding:
            return 3; // Seeding
        default:
            return 2;
    }
}

FfiTorrentSummary build_summary(const lt::torrent_handle& handle, const lt::torrent_status& st) {
    FfiTorrentSummary out;
    out.info_hash = info_hash_to_hex(st.info_hashes);
    out.name = st.name.empty() ? out.info_hash : st.name;
    out.state = map_torrent_state(st);
    out.progress = static_cast<double>(st.progress);
    out.total_wanted = st.total_wanted;
    out.total_done = st.total_wanted_done;
    auto ti = st.torrent_file.lock();
    out.total_size = ti ? ti->total_size() : st.total_wanted;
    out.download_rate = st.download_payload_rate;
    out.upload_rate = st.upload_payload_rate;
    out.total_uploaded = st.all_time_upload;

    int64_t denom = st.all_time_download > 0 ? st.all_time_download : out.total_done;
    out.ratio = denom > 0 ? static_cast<double>(st.all_time_upload) / static_cast<double>(denom) : 0.0;

    int64_t remaining = std::max<int64_t>(0, st.total_wanted - st.total_wanted_done);
    if (remaining == 0) {
        out.eta_secs = 0;
    } else if (st.download_payload_rate > 0) {
        out.eta_secs = remaining / st.download_payload_rate;
    } else {
        out.eta_secs = -1;
    }

    out.num_peers = st.num_peers;
    out.num_seeds = st.num_seeds;
    out.list_peers = st.list_peers;
    out.list_seeds = st.list_seeds;
    out.added_time = static_cast<int64_t>(st.added_time);
    out.save_path = st.save_path;
    out.error_message = st.errc ? st.errc.message() : std::string();
    out.is_paused = static_cast<bool>(st.flags & lt::torrent_flags::paused) &&
                    !static_cast<bool>(st.flags & lt::torrent_flags::auto_managed);
    out.download_limit = std::max(0, handle.download_limit());
    out.upload_limit = std::max(0, handle.upload_limit());
    out.magnet_uri = lt::make_magnet_uri(handle);
    return out;
}

bool write_bytes_atomic(const fs::path& path, const std::vector<char>& data) {
    try {
        fs::create_directories(path.parent_path());
        fs::path tmp = path;
        tmp += ".tmp";
        {
            std::ofstream ofs(tmp, std::ios::binary | std::ios::trunc);
            if (!ofs) return false;
            ofs.write(data.data(), static_cast<std::streamsize>(data.size()));
            ofs.flush();
            if (!ofs) return false;
        }
        fs::rename(tmp, path);
        return true;
    } catch (...) {
        return false;
    }
}

std::vector<char> read_all_bytes(const fs::path& path) {
    std::ifstream ifs(path, std::ios::binary | std::ios::ate);
    if (!ifs) return {};
    auto size = ifs.tellg();
    if (size <= 0) return {};
    std::vector<char> buf(static_cast<size_t>(size));
    ifs.seekg(0, std::ios::beg);
    ifs.read(buf.data(), size);
    return buf;
}

} // namespace

struct LibtorrentSession::Impl {
    fs::path resume_dir;
    std::unique_ptr<lt::session> session;
    std::unordered_map<std::string, lt::torrent_handle> handles;
    std::unordered_set<std::string> no_seed_hashes;
    bool is_shutdown = false;

    explicit Impl(std::string dir) : resume_dir(std::move(dir)) {
        fs::create_directories(resume_dir);
        load_no_seed_list();

        lt::settings_pack pack = lt::default_settings();
        pack.set_str(lt::settings_pack::user_agent, "AnduinOS-TorrentClient/2.1.0");
        pack.set_str(lt::settings_pack::peer_fingerprint, lt::generate_fingerprint("AT", 2, 1, 0, 0));
        pack.set_int(
            lt::settings_pack::alert_mask,
            lt::alert_category::error |
            lt::alert_category::status |
            lt::alert_category::storage |
            lt::alert_category::tracker
        );
        pack.set_bool(lt::settings_pack::enable_dht, true);
        pack.set_bool(lt::settings_pack::enable_lsd, true);
        pack.set_bool(lt::settings_pack::enable_upnp, true);
        pack.set_bool(lt::settings_pack::enable_natpmp, true);
        pack.set_int(lt::settings_pack::active_downloads, 8);
        pack.set_int(lt::settings_pack::active_seeds, 16);
        pack.set_int(lt::settings_pack::active_limit, 32);

        lt::session_params params(std::move(pack));
        session = std::make_unique<lt::session>(std::move(params));

        load_resume_files();
    }

    fs::path resume_path_for(const std::string& hash) const {
        return resume_dir / (hash + ".resume");
    }

    fs::path torrent_path_for(const std::string& hash) const {
        return resume_dir / (hash + ".torrent");
    }

    fs::path no_seed_list_path() const {
        return resume_dir / "no_seed.list";
    }

    void load_no_seed_list() {
        std::ifstream ifs(no_seed_list_path());
        if (!ifs) return;
        std::string line;
        while (std::getline(ifs, line)) {
            if (!line.empty()) {
                no_seed_hashes.insert(line);
            }
        }
    }

    void save_no_seed_list() const {
        std::ostringstream oss;
        for (const auto& h : no_seed_hashes) {
            oss << h << '\n';
        }
        std::string s = oss.str();
        std::vector<char> buf(s.begin(), s.end());
        write_bytes_atomic(no_seed_list_path(), buf);
    }

    void set_auto_seed(const std::string& hash, bool auto_seed) {
        if (auto_seed) {
            no_seed_hashes.erase(hash);
        } else {
            no_seed_hashes.insert(hash);
        }
        save_no_seed_list();
    }

    void save_torrent_metadata(const std::string& hash, const std::shared_ptr<const lt::torrent_info>& ti) {
        if (!ti) return;
        try {
            lt::create_torrent ct(*ti);
            std::vector<char> buf;
            lt::bencode(std::back_inserter(buf), ct.generate());
            write_bytes_atomic(torrent_path_for(hash), buf);
        } catch (...) {
        }
    }

    void load_resume_files() {
        if (!fs::exists(resume_dir)) return;
        for (const auto& entry : fs::directory_iterator(resume_dir)) {
            if (!entry.is_regular_file()) continue;
            if (entry.path().extension() != ".resume") continue;

            auto buf = read_all_bytes(entry.path());
            if (buf.empty()) continue;

            lt::error_code ec;
            lt::add_torrent_params atp = lt::read_resume_data(buf, ec);
            if (ec) continue;

            std::string hash = entry.path().stem().string();
            fs::path tpath = torrent_path_for(hash);
            if (!atp.ti && fs::exists(tpath)) {
                lt::error_code tec;
                auto ti = std::make_shared<lt::torrent_info>(tpath.string(), tec);
                if (!tec) {
                    atp.ti = ti;
                }
            }

            try {
                lt::torrent_handle h = session->add_torrent(std::move(atp));
                if (h.is_valid()) {
                    handles[info_hash_to_hex(h.info_hashes())] = h;
                }
            } catch (...) {
            }
        }
    }

    lt::torrent_handle find_handle(const std::string& hash) {
        auto it = handles.find(hash);
        if (it != handles.end() && it->second.is_valid()) {
            return it->second;
        }
        // Fallback scan in case handle map was slightly out of sync
        for (const auto& h : session->get_torrents()) {
            if (h.is_valid() && info_hash_to_hex(h.info_hashes()) == hash) {
                handles[hash] = h;
                return h;
            }
        }
        return {};
    }
};

LibtorrentSession::LibtorrentSession(std::string resume_dir)
    : impl_(std::make_unique<Impl>(std::move(resume_dir))) {}

LibtorrentSession::~LibtorrentSession() {
    shutdown();
}

void LibtorrentSession::apply_global_limits(int32_t download_bytes_per_sec, int32_t upload_bytes_per_sec) {
    if (!impl_ || !impl_->session) return;
    lt::settings_pack pack;
    pack.set_int(lt::settings_pack::download_rate_limit, std::max(0, download_bytes_per_sec));
    pack.set_int(lt::settings_pack::upload_rate_limit, std::max(0, upload_bytes_per_sec));
    impl_->session->apply_settings(pack);
}

void LibtorrentSession::apply_proxy(const FfiProxyConfig& proxy) {
    if (!impl_ || !impl_->session) return;
    lt::settings_pack pack;

    const bool has_auth = !proxy.username.empty();
    int lt_proxy_type = lt::settings_pack::none;
    if (proxy.proxy_type == 1) {
        lt_proxy_type = has_auth ? lt::settings_pack::socks5_pw : lt::settings_pack::socks5;
    } else if (proxy.proxy_type == 2) {
        lt_proxy_type = has_auth ? lt::settings_pack::http_pw : lt::settings_pack::http;
    }

    pack.set_int(lt::settings_pack::proxy_type, lt_proxy_type);
    pack.set_str(lt::settings_pack::proxy_hostname, std::string(proxy.host));
    pack.set_int(lt::settings_pack::proxy_port, proxy.port);
    pack.set_str(lt::settings_pack::proxy_username, std::string(proxy.username));
    pack.set_str(lt::settings_pack::proxy_password, std::string(proxy.password));
    pack.set_bool(lt::settings_pack::proxy_peer_connections, proxy.proxy_peer_connections);
    pack.set_bool(lt::settings_pack::proxy_hostnames, proxy.proxy_hostnames);
    pack.set_bool(lt::settings_pack::proxy_tracker_connections, lt_proxy_type != lt::settings_pack::none);
    impl_->session->apply_settings(pack);
}

rust::String LibtorrentSession::add_magnet(
    rust::Str magnet_uri,
    rust::Str save_path,
    bool start_paused,
    bool auto_seed
) {
    lt::error_code ec;
    lt::add_torrent_params atp = lt::parse_magnet_uri(std::string(magnet_uri), ec);
    if (ec) {
        throw std::runtime_error("Invalid magnet URI: " + ec.message());
    }
    atp.save_path = std::string(save_path);
    if (start_paused) {
        atp.flags |= lt::torrent_flags::paused;
        atp.flags &= ~lt::torrent_flags::auto_managed;
    } else {
        atp.flags &= ~lt::torrent_flags::paused;
        atp.flags |= lt::torrent_flags::auto_managed;
    }

    lt::torrent_handle h = impl_->session->add_torrent(std::move(atp));
    std::string hash = info_hash_to_hex(h.info_hashes());
    impl_->handles[hash] = h;
    impl_->set_auto_seed(hash, auto_seed);
    h.save_resume_data(lt::torrent_handle::save_info_dict);
    return rust::String(hash);
}

rust::String LibtorrentSession::add_torrent_file(
    rust::Str torrent_path,
    rust::Str save_path,
    rust::Slice<const uint8_t> file_priorities,
    bool start_paused,
    bool auto_seed
) {
    lt::error_code ec;
    auto ti = std::make_shared<lt::torrent_info>(std::string(torrent_path), ec);
    if (ec) {
        throw std::runtime_error("Failed to parse torrent file: " + ec.message());
    }

    lt::add_torrent_params atp;
    atp.ti = ti;
    atp.save_path = std::string(save_path);
    if (!file_priorities.empty()) {
        atp.file_priorities.reserve(file_priorities.size());
        for (uint8_t p : file_priorities) {
            atp.file_priorities.push_back(static_cast<lt::download_priority_t>(p));
        }
    }
    if (start_paused) {
        atp.flags |= lt::torrent_flags::paused;
        atp.flags &= ~lt::torrent_flags::auto_managed;
    } else {
        atp.flags &= ~lt::torrent_flags::paused;
        atp.flags |= lt::torrent_flags::auto_managed;
    }

    lt::torrent_handle h = impl_->session->add_torrent(std::move(atp));
    std::string hash = info_hash_to_hex(h.info_hashes());
    impl_->handles[hash] = h;
    impl_->set_auto_seed(hash, auto_seed);
    impl_->save_torrent_metadata(hash, ti);
    h.save_resume_data(lt::torrent_handle::save_info_dict);
    return rust::String(hash);
}

void LibtorrentSession::pause_torrent(rust::Str info_hash) {
    auto h = impl_->find_handle(std::string(info_hash));
    if (!h.is_valid()) return;
    h.unset_flags(lt::torrent_flags::auto_managed);
    h.pause();
    h.save_resume_data(lt::torrent_handle::save_info_dict);
}

void LibtorrentSession::resume_torrent(rust::Str info_hash) {
    auto h = impl_->find_handle(std::string(info_hash));
    if (!h.is_valid()) return;
    h.set_flags(lt::torrent_flags::auto_managed);
    h.resume();
    h.save_resume_data(lt::torrent_handle::save_info_dict);
}

void LibtorrentSession::force_recheck(rust::Str info_hash) {
    auto h = impl_->find_handle(std::string(info_hash));
    if (!h.is_valid()) return;
    h.force_recheck();
}

void LibtorrentSession::force_reannounce(rust::Str info_hash) {
    auto h = impl_->find_handle(std::string(info_hash));
    if (!h.is_valid()) return;
    h.force_reannounce(0, -1, lt::torrent_handle::ignore_min_interval);
    h.force_dht_announce();
}

void LibtorrentSession::redownload_torrent(rust::Str info_hash) {
    std::string hash(info_hash);
    auto h = impl_->find_handle(hash);
    if (!h.is_valid()) return;

    auto st = h.status(lt::torrent_handle::query_save_path | lt::torrent_handle::query_torrent_file);
    std::string save_path = st.save_path;
    auto ti = st.torrent_file.lock();
    if (!ti) {
        ti = h.torrent_file();
    }
    std::string magnet = lt::make_magnet_uri(h);
    auto trackers = h.trackers();
    auto priorities = h.get_file_priorities();
    int dl_limit = h.download_limit();
    int ul_limit = h.upload_limit();
    bool auto_seed = impl_->no_seed_hashes.count(hash) == 0;

    // Remove existing torrent and its local files
    impl_->session->remove_torrent(h, lt::session::delete_files);
    impl_->handles.erase(hash);
    std::error_code ec;
    fs::remove(impl_->resume_path_for(hash), ec);

    // Re-add fresh
    lt::add_torrent_params atp;
    if (ti) {
        atp.ti = std::make_shared<lt::torrent_info>(*ti);
        atp.file_priorities = std::move(priorities);
    } else {
        lt::error_code mec;
        atp = lt::parse_magnet_uri(magnet, mec);
        if (mec) return;
    }
    atp.save_path = save_path;
    atp.flags &= ~lt::torrent_flags::paused;
    atp.flags |= lt::torrent_flags::auto_managed;

    lt::torrent_handle nh = impl_->session->add_torrent(std::move(atp));
    if (nh.is_valid()) {
        if (!trackers.empty()) {
            nh.replace_trackers(trackers);
        }
        if (dl_limit > 0) nh.set_download_limit(dl_limit);
        if (ul_limit > 0) nh.set_upload_limit(ul_limit);
        std::string new_hash = info_hash_to_hex(nh.info_hashes());
        impl_->handles[new_hash] = nh;
        impl_->set_auto_seed(new_hash, auto_seed);
        if (ti) {
            impl_->save_torrent_metadata(new_hash, ti);
        }
        nh.save_resume_data(lt::torrent_handle::save_info_dict);
    }
}

void LibtorrentSession::remove_torrent(rust::Str info_hash, bool delete_files) {
    std::string hash(info_hash);
    auto h = impl_->find_handle(hash);
    if (h.is_valid()) {
        lt::remove_flags_t flags{};
        if (delete_files) {
            flags |= lt::session::delete_files;
        }
        impl_->session->remove_torrent(h, flags);
    }
    impl_->handles.erase(hash);
    impl_->set_auto_seed(hash, true);
    std::error_code ec;
    fs::remove(impl_->resume_path_for(hash), ec);
    fs::remove(impl_->torrent_path_for(hash), ec);
}

void LibtorrentSession::set_torrent_limits(rust::Str info_hash, int32_t download_bytes_per_sec, int32_t upload_bytes_per_sec) {
    auto h = impl_->find_handle(std::string(info_hash));
    if (!h.is_valid()) return;
    h.set_download_limit(std::max(0, download_bytes_per_sec));
    h.set_upload_limit(std::max(0, upload_bytes_per_sec));
    h.save_resume_data(lt::torrent_handle::save_info_dict);
}

void LibtorrentSession::set_file_priority(rust::Str info_hash, int32_t file_index, uint8_t priority) {
    auto h = impl_->find_handle(std::string(info_hash));
    if (!h.is_valid()) return;
    h.file_priority(lt::file_index_t{file_index}, static_cast<lt::download_priority_t>(priority));
    h.save_resume_data(lt::torrent_handle::save_info_dict);
}

void LibtorrentSession::add_tracker(rust::Str info_hash, rust::Str url, int32_t tier) {
    auto h = impl_->find_handle(std::string(info_hash));
    if (!h.is_valid()) return;
    lt::announce_entry ae{std::string(url)};
    ae.tier = static_cast<uint8_t>(std::clamp(tier, 0, 255));
    h.add_tracker(ae);
    h.save_resume_data(lt::torrent_handle::save_info_dict);
}

void LibtorrentSession::remove_tracker(rust::Str info_hash, rust::Str url) {
    auto h = impl_->find_handle(std::string(info_hash));
    if (!h.is_valid()) return;
    std::string target(url);
    auto trackers = h.trackers();
    trackers.erase(
        std::remove_if(trackers.begin(), trackers.end(), [&](const lt::announce_entry& ae) {
            return ae.url == target;
        }),
        trackers.end()
    );
    h.replace_trackers(trackers);
    h.save_resume_data(lt::torrent_handle::save_info_dict);
}

rust::Vec<FfiEngineEvent> LibtorrentSession::poll_events() {
    rust::Vec<FfiEngineEvent> events;
    if (!impl_ || !impl_->session) return events;

    std::vector<lt::alert*> alerts;
    impl_->session->pop_alerts(&alerts);

    for (lt::alert* a : alerts) {
        if (auto* rd = lt::alert_cast<lt::save_resume_data_alert>(a)) {
            if (rd->handle.is_valid()) {
                std::string hash = info_hash_to_hex(rd->handle.info_hashes());
                auto buf = lt::write_resume_data_buf(rd->params);
                write_bytes_atomic(impl_->resume_path_for(hash), buf);
            }
        } else if (auto* md = lt::alert_cast<lt::metadata_received_alert>(a)) {
            if (md->handle.is_valid()) {
                std::string hash = info_hash_to_hex(md->handle.info_hashes());
                impl_->handles[hash] = md->handle;
                auto ti = md->handle.torrent_file();
                impl_->save_torrent_metadata(hash, ti);
                md->handle.save_resume_data(lt::torrent_handle::save_info_dict);

                FfiEngineEvent ev;
                ev.kind = 1; // MetadataReceived
                ev.info_hash = hash;
                ev.name = ti ? ti->name() : hash;
                ev.message = "";
                events.push_back(std::move(ev));
            }
        } else if (auto* fin = lt::alert_cast<lt::torrent_finished_alert>(a)) {
            if (fin->handle.is_valid()) {
                auto st = fin->handle.status();
                std::string hash = info_hash_to_hex(st.info_hashes);
                const bool should_pause = impl_->no_seed_hashes.count(hash) > 0;
                if (should_pause) {
                    fin->handle.unset_flags(lt::torrent_flags::auto_managed);
                    fin->handle.pause();
                }
                fin->handle.save_resume_data(lt::torrent_handle::save_info_dict);

                // Only notify if actual payload was downloaded during this session
                if (st.total_payload_download > 0) {
                    FfiEngineEvent ev;
                    ev.kind = should_pause ? 3 : 0; // 0 = Finished+Seeding, 3 = Finished+Paused
                    ev.info_hash = hash;
                    ev.name = st.name.empty() ? hash : st.name;
                    ev.message = st.save_path;
                    events.push_back(std::move(ev));
                }
            }
        } else if (auto* err = lt::alert_cast<lt::torrent_error_alert>(a)) {
            if (err->handle.is_valid()) {
                std::string hash = info_hash_to_hex(err->handle.info_hashes());
                FfiEngineEvent ev;
                ev.kind = 2; // Error
                ev.info_hash = hash;
                ev.name = err->torrent_name();
                ev.message = err->error.message();
                events.push_back(std::move(ev));
            }
        }
    }

    return events;
}

rust::Vec<FfiTorrentSummary> LibtorrentSession::list_torrents() {
    rust::Vec<FfiTorrentSummary> out;
    if (!impl_ || !impl_->session) return out;

    auto torrents = impl_->session->get_torrents();
    out.reserve(torrents.size());
    for (const auto& h : torrents) {
        if (!h.is_valid()) continue;
        auto st = h.status(
            lt::torrent_handle::query_name |
            lt::torrent_handle::query_save_path |
            lt::torrent_handle::query_torrent_file |
            lt::torrent_handle::query_accurate_download_counters
        );
        std::string hash = info_hash_to_hex(st.info_hashes);
        impl_->handles[hash] = h;
        out.push_back(build_summary(h, st));
    }
    return out;
}

FfiTorrentDetails LibtorrentSession::get_torrent_details(rust::Str info_hash) {
    FfiTorrentDetails out;
    out.found = false;
    if (!impl_ || !impl_->session) return out;

    auto h = impl_->find_handle(std::string(info_hash));
    if (!h.is_valid()) return out;

    auto st = h.status(
        lt::torrent_handle::query_name |
        lt::torrent_handle::query_save_path |
        lt::torrent_handle::query_torrent_file |
        lt::torrent_handle::query_pieces |
        lt::torrent_handle::query_accurate_download_counters
    );

    out.found = true;
    out.summary = build_summary(h, st);

    auto ti = st.torrent_file.lock();
    if (!ti) {
        ti = h.torrent_file();
    }
    if (ti) {
        out.num_pieces = ti->num_pieces();
        out.piece_length = ti->piece_length();
        out.comment = ti->comment();
        out.creator = ti->creator();

        out.pieces_have.reserve(static_cast<size_t>(ti->num_pieces()));
        for (int i = 0; i < ti->num_pieces(); ++i) {
            bool have = i < static_cast<int>(st.pieces.size()) && st.pieces.get_bit(lt::piece_index_t{i});
            out.pieces_have.push_back(have ? 1 : 0);
        }

        const auto& fs_storage = ti->files();
        std::vector<int64_t> file_progress;
        h.file_progress(file_progress, lt::torrent_handle::piece_granularity);
        auto priorities = h.get_file_priorities();

        int num_files = fs_storage.num_files();
        out.files.reserve(static_cast<size_t>(num_files));
        for (int i = 0; i < num_files; ++i) {
            lt::file_index_t idx{i};
            int64_t fsize = fs_storage.file_size(idx);
            int64_t fdone = i < static_cast<int>(file_progress.size()) ? file_progress[i] : 0;
            uint8_t prio = i < static_cast<int>(priorities.size()) ? static_cast<uint8_t>(priorities[i]) : 4;

            FfiFileEntry fe;
            fe.index = i;
            fe.path = fs_storage.file_path(idx);
            fe.size = fsize;
            fe.progress = fsize > 0 ? std::clamp(static_cast<double>(fdone) / static_cast<double>(fsize), 0.0, 1.0) : 1.0;
            fe.priority = prio;
            out.files.push_back(std::move(fe));
        }
    }

    auto trackers = h.trackers();
    out.trackers.reserve(trackers.size());
    for (const auto& ae : trackers) {
        FfiTrackerEntry te;
        te.url = ae.url;
        te.tier = static_cast<int32_t>(ae.tier);
        te.status = "Idle";
        te.message = "";
        te.peers = 0;
        te.seeds = -1;
        te.leechers = -1;

        bool any_working = false;
        bool any_updating = false;
        std::string last_err_msg;

        for (const auto& ep : ae.endpoints) {
            for (const auto& info : ep.info_hashes) {
                if (info.scrape_complete >= 0) te.seeds = std::max(te.seeds, info.scrape_complete);
                if (info.scrape_incomplete >= 0) te.leechers = std::max(te.leechers, info.scrape_incomplete);

                if (info.updating) {
                    any_updating = true;
                } else if (info.last_error) {
                    if (last_err_msg.empty()) {
                        last_err_msg = info.message.empty() ? info.last_error.message() : info.message;
                    }
                } else if (info.fails == 0 && (info.scrape_complete >= 0 || info.next_announce != lt::time_point{})) {
                    any_working = true;
                }
            }
        }

        if (any_working) {
            te.status = "Working";
            te.message = "";
        } else if (any_updating) {
            te.status = "Updating";
            te.message = "";
        } else if (!last_err_msg.empty()) {
            te.status = "Error";
            te.message = last_err_msg;
        }
        out.trackers.push_back(std::move(te));
    }

    std::vector<lt::peer_info> peers;
    h.get_peer_info(peers);
    out.peers.reserve(peers.size());
    for (const auto& pi : peers) {
        FfiPeerEntry pe;
        pe.ip = pi.ip.address().to_string();
        pe.port = pi.ip.port();
        pe.client = pi.client;
        pe.progress = static_cast<double>(pi.progress);
        pe.download_rate = pi.payload_down_speed;
        pe.upload_rate = pi.payload_up_speed;
        pe.total_download = pi.total_download;
        pe.total_upload = pi.total_upload;
        pe.flags = format_peer_flags(pi.flags);
        out.peers.push_back(std::move(pe));
    }

    return out;
}

void LibtorrentSession::save_resume_data_periodic() {
    if (!impl_ || impl_->is_shutdown || !impl_->session) return;
    for (const auto& h : impl_->session->get_torrents()) {
        if (!h.is_valid()) continue;
        h.save_resume_data(
            lt::torrent_handle::only_if_modified |
            lt::torrent_handle::save_info_dict
        );
    }
}

void LibtorrentSession::shutdown() {
    if (!impl_ || impl_->is_shutdown || !impl_->session) return;
    impl_->is_shutdown = true;

    impl_->session->pause();

    int outstanding = 0;
    for (const auto& h : impl_->session->get_torrents()) {
        if (!h.is_valid()) continue;
        auto st = h.status();
        if (!st.has_metadata && !st.need_save_resume) continue;
        h.save_resume_data(
            lt::torrent_handle::flush_disk_cache |
            lt::torrent_handle::save_info_dict
        );
        ++outstanding;
    }

    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (outstanding > 0 && std::chrono::steady_clock::now() < deadline) {
        if (!impl_->session->wait_for_alert(std::chrono::milliseconds(100))) {
            continue;
        }
        std::vector<lt::alert*> alerts;
        impl_->session->pop_alerts(&alerts);
        for (lt::alert* a : alerts) {
            if (auto* rd = lt::alert_cast<lt::save_resume_data_alert>(a)) {
                if (rd->handle.is_valid()) {
                    std::string hash = info_hash_to_hex(rd->handle.info_hashes());
                    auto buf = lt::write_resume_data_buf(rd->params);
                    write_bytes_atomic(impl_->resume_path_for(hash), buf);
                }
                --outstanding;
            } else if (lt::alert_cast<lt::save_resume_data_failed_alert>(a)) {
                --outstanding;
            }
        }
    }

    impl_->handles.clear();
    impl_->session.reset();
}

std::unique_ptr<LibtorrentSession> create_session(rust::Str resume_dir) {
    return std::make_unique<LibtorrentSession>(std::string(resume_dir));
}

FfiTorrentPreview inspect_torrent_file(rust::Str torrent_path) {
    lt::error_code ec;
    lt::torrent_info ti(std::string(torrent_path), ec);
    if (ec) {
        throw std::runtime_error("Cannot open torrent file: " + ec.message());
    }
    FfiTorrentPreview preview;
    preview.info_hash = info_hash_to_hex(ti.info_hashes());
    preview.name = ti.name();
    preview.total_size = ti.total_size();
    preview.is_magnet = false;

    const auto& fs_storage = ti.files();
    int n = fs_storage.num_files();
    preview.files.reserve(static_cast<size_t>(n));
    for (int i = 0; i < n; ++i) {
        lt::file_index_t idx{i};
        FfiPreviewFile pf;
        pf.index = i;
        pf.path = fs_storage.file_path(idx);
        pf.size = fs_storage.file_size(idx);
        preview.files.push_back(std::move(pf));
    }
    return preview;
}

FfiTorrentPreview inspect_magnet_uri(rust::Str magnet_uri) {
    lt::error_code ec;
    lt::add_torrent_params atp = lt::parse_magnet_uri(std::string(magnet_uri), ec);
    if (ec) {
        throw std::runtime_error("Invalid magnet URI: " + ec.message());
    }
    FfiTorrentPreview preview;
    preview.info_hash = info_hash_to_hex(atp.info_hashes);
    preview.name = atp.name.empty() ? preview.info_hash : atp.name;
    preview.total_size = 0;
    preview.is_magnet = true;
    return preview;
}

} // namespace anduinos_torrent
