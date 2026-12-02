// Announce one pre-signed BEP 44 mutable item (this project's BEP 46-style
// snapshot pointer) to the Mainline DHT.
//
// The record is signed elsewhere, by the pipeline that holds the private key.
// This helper takes the finished signature and sequence, so the process that
// talks to the DHT holds no key. session::dht_put_item() hands its callback
// the signature and sequence to fill in, which is what lets them be supplied.
// See https://www.libtorrent.org/single-page-ref.html#dht_put_item and
// https://www.libtorrent.org/reference-Alerts.html#dht_mutable_item_alert.

#include <array>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

#include <openssl/evp.h>

#include "libtorrent/alert_types.hpp"
#include "libtorrent/bencode.hpp"
#include "libtorrent/kademlia/ed25519.hpp"
#include "libtorrent/kademlia/item.hpp"
#include "libtorrent/session.hpp"
#include "libtorrent/session_params.hpp"
#include "libtorrent/span.hpp"

namespace lt = libtorrent;
namespace dht = libtorrent::dht;

namespace {

bool decode_hex(std::string const& input, lt::span<char> output) {
    auto const output_size = static_cast<std::size_t>(output.size());
    if (input.size() != output_size * 2) return false;
    auto decode_nibble = [](char value) -> int {
        if (value >= '0' && value <= '9') return value - '0';
        if (value >= 'a' && value <= 'f') return value - 'a' + 10;
        if (value >= 'A' && value <= 'F') return value - 'A' + 10;
        return -1;
    };
    for (std::size_t index = 0; index < output_size; ++index) {
        int const high = decode_nibble(input[index * 2]);
        int const low = decode_nibble(input[index * 2 + 1]);
        if (high < 0 || low < 0) return false;
        output[index] = static_cast<char>((high << 4) | low);
    }
    return true;
}

bool wait_for_bootstrap(lt::session& session, std::chrono::seconds timeout) {
    auto const deadline = std::chrono::steady_clock::now() + timeout;
    while (std::chrono::steady_clock::now() < deadline) {
        session.wait_for_alert(std::chrono::seconds(1));
        std::vector<lt::alert*> alerts;
        session.pop_alerts(&alerts);
        for (lt::alert const* alert : alerts) {
            if (lt::alert_cast<lt::dht_bootstrap_alert>(alert) != nullptr) return true;
        }
    }
    return false;
}

bool verify_mutable_item(
    lt::entry const& item,
    std::string const& salt,
    std::int64_t sequence,
    dht::public_key const& public_key,
    std::array<char, 64> const& signature
) {
    std::vector<char> encoded_value;
    lt::bencode(std::back_inserter(encoded_value), item);
    std::string message;
    if (!salt.empty()) {
        message += "4:salt" + std::to_string(salt.size()) + ":" + salt;
    }
    message += "3:seqi" + std::to_string(sequence) + "e1:v";
    message.append(encoded_value.data(), encoded_value.size());

    EVP_PKEY* key = EVP_PKEY_new_raw_public_key(
        EVP_PKEY_ED25519,
        nullptr,
        reinterpret_cast<unsigned char const*>(public_key.bytes.data()),
        public_key.bytes.size()
    );
    if (key == nullptr) return false;
    EVP_MD_CTX* context = EVP_MD_CTX_new();
    if (context == nullptr) {
        EVP_PKEY_free(key);
        return false;
    }
    int const initialized = EVP_DigestVerifyInit(context, nullptr, nullptr, nullptr, key);
    int const verified = initialized == 1
        ? EVP_DigestVerify(
            context,
            reinterpret_cast<unsigned char const*>(signature.data()),
            signature.size(),
            reinterpret_cast<unsigned char const*>(message.data()),
            message.size()
        )
        : 0;
    EVP_MD_CTX_free(context);
    EVP_PKEY_free(key);
    return verified == 1;
}

struct observed_item {
    std::int64_t sequence = 0;
    std::string value;
};

// The highest validly signed item the DHT currently returns for this key.
observed_item highest_verified_item(
    lt::session& session,
    dht::public_key const& public_key,
    std::string const& salt,
    std::chrono::seconds timeout
) {
    session.dht_get_item(public_key.bytes, salt);
    auto const deadline = std::chrono::steady_clock::now() + timeout;
    observed_item highest;
    bool authoritative = false;

    while (!authoritative && std::chrono::steady_clock::now() < deadline) {
        session.wait_for_alert(std::chrono::seconds(1));
        std::vector<lt::alert*> alerts;
        session.pop_alerts(&alerts);
        for (lt::alert const* alert : alerts) {
            auto const* item = lt::alert_cast<lt::dht_mutable_item_alert>(alert);
            if (item == nullptr || item->salt != salt || item->key != public_key.bytes) continue;

            if (item->seq > highest.sequence
                && item->item.type() == lt::entry::string_t
                && verify_mutable_item(item->item, salt, item->seq, public_key, item->signature)) {
                highest.sequence = item->seq;
                highest.value = item->item.string();
            }
            authoritative = authoritative || item->authoritative;
        }
    }

    if (!authoritative) throw std::runtime_error("DHT lookup did not reach authoritative completion");
    return highest;
}

[[noreturn]] void usage() {
    std::cerr << "Usage: nano-dht-put --public-key <64 hex> --salt <salt> --sequence <n>"
                 " --info-hash <64 hex> --signature <128 hex>\n";
    std::exit(2);
}

}  // namespace

int main(int argc, char* argv[]) {
    std::string public_key_hex;
    std::string salt;
    std::string sequence_text;
    std::string info_hash;
    std::string signature_hex;
    for (int index = 1; index < argc; ++index) {
        std::string const argument = argv[index];
        if (argument == "--public-key" && index + 1 < argc) public_key_hex = argv[++index];
        else if (argument == "--salt" && index + 1 < argc) salt = argv[++index];
        else if (argument == "--sequence" && index + 1 < argc) sequence_text = argv[++index];
        else if (argument == "--info-hash" && index + 1 < argc) info_hash = argv[++index];
        else if (argument == "--signature" && index + 1 < argc) signature_hex = argv[++index];
        else usage();
    }
    if (salt.empty() || salt.size() > 64) usage();
    if (sequence_text.empty() || sequence_text.size() > 18
        || sequence_text.find_first_not_of("0123456789") != std::string::npos) usage();
    std::int64_t const sequence = std::stoll(sequence_text);
    if (sequence < 1) usage();

    dht::public_key public_key;
    std::array<char, 32> value_bytes{};
    std::array<char, 64> signature{};
    if (!decode_hex(public_key_hex, public_key.bytes)
        || !decode_hex(info_hash, value_bytes)
        || !decode_hex(signature_hex, signature)) usage();
    std::string const value(value_bytes.data(), value_bytes.size());

    if (!verify_mutable_item(lt::entry(value), salt, sequence, public_key, signature)) {
        std::cerr << "record signature does not verify\n";
        return 2;
    }

    lt::settings_pack settings;
    settings.set_bool(lt::settings_pack::enable_dht, true);
    settings.set_int(
        lt::settings_pack::alert_mask,
        lt::alert_category::dht | lt::alert_category::error
    );
    settings.set_str(lt::settings_pack::listen_interfaces, "0.0.0.0:0,[::]:0");
    lt::session session(settings);

    try {
        if (!wait_for_bootstrap(session, std::chrono::seconds(120))) {
            throw std::runtime_error("DHT bootstrap timed out");
        }
        observed_item const observed = highest_verified_item(
            session, public_key, salt, std::chrono::seconds(120)
        );
        // Nodes keep the higher sequence, so a record at or below a different
        // one already stored would be announced to nobody.
        if (observed.sequence > sequence) {
            throw std::runtime_error(
                "DHT already holds sequence " + std::to_string(observed.sequence)
                + ", above this record's " + std::to_string(sequence)
            );
        }
        if (observed.sequence == sequence && observed.value != value) {
            throw std::runtime_error(
                "DHT already holds a different value at sequence " + std::to_string(sequence)
            );
        }
        session.dht_put_item(
            public_key.bytes,
            [value, signature, sequence](
                lt::entry& entry,
                std::array<char, 64>& put_signature,
                std::int64_t& put_sequence,
                std::string const&
            ) {
                entry = value;
                put_signature = signature;
                put_sequence = sequence;
            },
            salt
        );

        auto const deadline = std::chrono::steady_clock::now() + std::chrono::seconds(120);
        while (std::chrono::steady_clock::now() < deadline) {
            session.wait_for_alert(std::chrono::seconds(1));
            std::vector<lt::alert*> alerts;
            session.pop_alerts(&alerts);
            for (lt::alert const* alert : alerts) {
                auto const* put = lt::alert_cast<lt::dht_put_alert>(alert);
                if (put == nullptr || put->salt != salt) continue;
                std::cout << "{\"sequence\":" << put->seq
                          << ",\"direct_acknowledgements\":" << put->num_success
                          << ",\"observed_sequence\":" << observed.sequence << "}\n";
                return 0;
            }
        }
        throw std::runtime_error("DHT put timed out");
    } catch (std::exception const& error) {
        std::cerr << error.what() << "\n";
        return 1;
    }
}
