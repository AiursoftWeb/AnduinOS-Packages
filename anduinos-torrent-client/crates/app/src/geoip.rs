// SPDX-License-Identifier: GPL-3.0-or-later

use std::fs;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use std::path::PathBuf;
use std::sync::OnceLock;

use crate::i18n::i18n;

const COUNTRY_BEGIN: u32 = 16_776_960; // 0xFFFF00

#[derive(Debug, Clone)]
pub struct CountryInfo {
    pub flag: String,
    pub code: &'static str,
    pub name: String,
}

struct GeoIpDb {
    v4: Option<Vec<u8>>,
    v6: Option<Vec<u8>>,
}

static GEOIP_DB: OnceLock<GeoIpDb> = OnceLock::new();

fn candidate_paths(filename: &str) -> Vec<PathBuf> {
    let mut paths = Vec::new();
    if let Some(data_dir) = dirs::data_local_dir() {
        paths.push(data_dir.join("anduinos-torrent-client").join(filename));
    }
    paths.push(PathBuf::from("/usr/share/GeoIP").join(filename));
    paths.push(PathBuf::from("/app/share/GeoIP").join(filename));
    paths.push(PathBuf::from("/var/lib/GeoIP").join(filename));
    paths
}

fn load_first_existing(filename: &str) -> Option<Vec<u8>> {
    for path in candidate_paths(filename) {
        if let Ok(bytes) = fs::read(&path) {
            if bytes.len() >= 12 {
                return Some(bytes);
            }
        }
    }
    None
}

fn db() -> &'static GeoIpDb {
    GEOIP_DB.get_or_init(|| GeoIpDb {
        v4: load_first_existing("GeoIP.dat"),
        v6: load_first_existing("GeoIPv6.dat"),
    })
}

fn read_u24_le(buf: &[u8], idx: usize) -> Option<u32> {
    let b0 = *buf.get(idx)? as u32;
    let b1 = *buf.get(idx + 1)? as u32;
    let b2 = *buf.get(idx + 2)? as u32;
    Some(b0 | (b1 << 8) | (b2 << 16))
}

fn lookup_v4_id(data: &[u8], ip: Ipv4Addr) -> Option<usize> {
    let bits = u32::from(ip);
    let mut offset: u32 = 0;
    for depth in (0..32).rev() {
        let base = (offset as usize).checked_mul(6)?;
        let branch = if ((bits >> depth) & 1) == 0 {
            read_u24_le(data, base)?
        } else {
            read_u24_le(data, base + 3)?
        };
        if branch >= COUNTRY_BEGIN {
            return Some((branch - COUNTRY_BEGIN) as usize);
        }
        offset = branch;
    }
    None
}

fn lookup_v6_id(data: &[u8], ip: Ipv6Addr) -> Option<usize> {
    let octets = ip.octets();
    let mut offset: u32 = 0;
    for bit_idx in 0..128 {
        let byte = octets[bit_idx / 8];
        let bit = (byte >> (7 - (bit_idx % 8))) & 1;
        let base = (offset as usize).checked_mul(6)?;
        let branch = if bit == 0 {
            read_u24_le(data, base)?
        } else {
            read_u24_le(data, base + 3)?
        };
        if branch >= COUNTRY_BEGIN {
            return Some((branch - COUNTRY_BEGIN) as usize);
        }
        offset = branch;
    }
    None
}

fn is_local_v4(ip: Ipv4Addr) -> bool {
    ip.is_private() || ip.is_loopback() || ip.is_link_local()
}

fn is_local_v6(ip: Ipv6Addr) -> bool {
    ip.is_loopback()
        || ip.is_unicast_link_local()
        || (ip.segments()[0] & 0xfe00) == 0xfc00
}

pub fn country_code_to_flag(code: &str) -> String {
    let bytes = code.as_bytes();
    if bytes.len() == 2
        && bytes[0].is_ascii_uppercase()
        && bytes[1].is_ascii_uppercase()
        && !matches!(code, "AP" | "A1" | "A2" | "O1")
    {
        let c1 = char::from_u32(0x1F1E6 + (bytes[0] - b'A') as u32);
        let c2 = char::from_u32(0x1F1E6 + (bytes[1] - b'A') as u32);
        if let (Some(a), Some(b)) = (c1, c2) {
            return format!("{a}{b}");
        }
    }
    "🌐".to_string()
}

pub fn lookup_ip(ip_str: &str) -> CountryInfo {
    let Ok(ip) = ip_str.parse::<IpAddr>() else {
        return CountryInfo {
            flag: "🌐".to_string(),
            code: "--",
            name: i18n("Unknown"),
        };
    };

    let country_id = match ip {
        IpAddr::V4(v4) => {
            if is_local_v4(v4) {
                return CountryInfo {
                    flag: "🏠".to_string(),
                    code: "LAN",
                    name: i18n("Local Network"),
                };
            }
            db().v4.as_deref().and_then(|d| lookup_v4_id(d, v4))
        }
        IpAddr::V6(v6) => {
            if let Some(mapped_v4) = v6.to_ipv4_mapped() {
                if is_local_v4(mapped_v4) {
                    return CountryInfo {
                        flag: "🏠".to_string(),
                        code: "LAN",
                        name: i18n("Local Network"),
                    };
                }
                db().v4.as_deref().and_then(|d| lookup_v4_id(d, mapped_v4))
            } else if is_local_v6(v6) {
                return CountryInfo {
                    flag: "🏠".to_string(),
                    code: "LAN",
                    name: i18n("Local Network"),
                };
            } else {
                db().v6.as_deref().and_then(|d| lookup_v6_id(d, v6))
            }
        }
    };

    if let Some(id) = country_id {
        if id > 0 && id < COUNTRY_CODES.len() {
            let code = COUNTRY_CODES[id];
            let name = COUNTRY_NAMES[id].to_string();
            return CountryInfo {
                flag: country_code_to_flag(code),
                code,
                name,
            };
        }
    }

    CountryInfo {
        flag: "🌐".to_string(),
        code: "--",
        name: i18n("Unknown"),
    }
}

const COUNTRY_CODES: [&str; 256] = [
    "--", "AP", "EU", "AD", "AE", "AF", "AG", "AI", "AL", "AM", "CW", "AO", "AQ", "AR", "AS", "AT",
    "AU", "AW", "AZ", "BA", "BB", "BD", "BE", "BF", "BG", "BH", "BI", "BJ", "BM", "BN", "BO", "BR",
    "BS", "BT", "BV", "BW", "BY", "BZ", "CA", "CC", "CD", "CF", "CG", "CH", "CI", "CK", "CL", "CM",
    "CN", "CO", "CR", "CU", "CV", "CX", "CY", "CZ", "DE", "DJ", "DK", "DM", "DO", "DZ", "EC", "EE",
    "EG", "EH", "ER", "ES", "ET", "FI", "FJ", "FK", "FM", "FO", "FR", "SX", "GA", "GB", "GD", "GE",
    "GF", "GH", "GI", "GL", "GM", "GN", "GP", "GQ", "GR", "GS", "GT", "GU", "GW", "GY", "HK", "HM",
    "HN", "HR", "HT", "HU", "ID", "IE", "IL", "IN", "IO", "IQ", "IR", "IS", "IT", "JM", "JO", "JP",
    "KE", "KG", "KH", "KI", "KM", "KN", "KP", "KR", "KW", "KY", "KZ", "LA", "LB", "LC", "LI", "LK",
    "LR", "LS", "LT", "LU", "LV", "LY", "MA", "MC", "MD", "MG", "MH", "MK", "ML", "MM", "MN", "MO",
    "MP", "MQ", "MR", "MS", "MT", "MU", "MV", "MW", "MX", "MY", "MZ", "NA", "NC", "NE", "NF", "NG",
    "NI", "NL", "NO", "NP", "NR", "NU", "NZ", "OM", "PA", "PE", "PF", "PG", "PH", "PK", "PL", "PM",
    "PN", "PR", "PS", "PT", "PW", "PY", "QA", "RE", "RO", "RU", "RW", "SA", "SB", "SC", "SD", "SE",
    "SG", "SH", "SI", "SJ", "SK", "SL", "SM", "SN", "SO", "SR", "ST", "SV", "SY", "SZ", "TC", "TD",
    "TF", "TG", "TH", "TJ", "TK", "TM", "TN", "TO", "TL", "TR", "TT", "TV", "TW", "TZ", "UA", "UG",
    "UM", "US", "UY", "UZ", "VA", "VC", "VE", "VG", "VI", "VN", "VU", "WF", "WS", "YE", "YT", "RS",
    "ZA", "ZM", "ME", "ZW", "A1", "A2", "O1", "AX", "GG", "IM", "JE", "BL", "MF", "BQ", "SS", "O1",
];

const COUNTRY_NAMES: [&str; 256] = [
    "N/A",
    "Asia/Pacific Region",
    "Europe",
    "Andorra",
    "United Arab Emirates",
    "Afghanistan",
    "Antigua and Barbuda",
    "Anguilla",
    "Albania",
    "Armenia",
    "Curacao",
    "Angola",
    "Antarctica",
    "Argentina",
    "American Samoa",
    "Austria",
    "Australia",
    "Aruba",
    "Azerbaijan",
    "Bosnia and Herzegovina",
    "Barbados",
    "Bangladesh",
    "Belgium",
    "Burkina Faso",
    "Bulgaria",
    "Bahrain",
    "Burundi",
    "Benin",
    "Bermuda",
    "Brunei Darussalam",
    "Bolivia",
    "Brazil",
    "Bahamas",
    "Bhutan",
    "Bouvet Island",
    "Botswana",
    "Belarus",
    "Belize",
    "Canada",
    "Cocos (Keeling) Islands",
    "Congo, The Democratic Republic of the",
    "Central African Republic",
    "Congo",
    "Switzerland",
    "Cote D'Ivoire",
    "Cook Islands",
    "Chile",
    "Cameroon",
    "China",
    "Colombia",
    "Costa Rica",
    "Cuba",
    "Cape Verde",
    "Christmas Island",
    "Cyprus",
    "Czech Republic",
    "Germany",
    "Djibouti",
    "Denmark",
    "Dominica",
    "Dominican Republic",
    "Algeria",
    "Ecuador",
    "Estonia",
    "Egypt",
    "Western Sahara",
    "Eritrea",
    "Spain",
    "Ethiopia",
    "Finland",
    "Fiji",
    "Falkland Islands (Malvinas)",
    "Micronesia, Federated States of",
    "Faroe Islands",
    "France",
    "Sint Maarten (Dutch part)",
    "Gabon",
    "United Kingdom",
    "Grenada",
    "Georgia",
    "French Guiana",
    "Ghana",
    "Gibraltar",
    "Greenland",
    "Gambia",
    "Guinea",
    "Guadeloupe",
    "Equatorial Guinea",
    "Greece",
    "South Georgia and the South Sandwich Islands",
    "Guatemala",
    "Guam",
    "Guinea-Bissau",
    "Guyana",
    "Hong Kong",
    "Heard Island and McDonald Islands",
    "Honduras",
    "Croatia",
    "Haiti",
    "Hungary",
    "Indonesia",
    "Ireland",
    "Israel",
    "India",
    "British Indian Ocean Territory",
    "Iraq",
    "Iran, Islamic Republic of",
    "Iceland",
    "Italy",
    "Jamaica",
    "Jordan",
    "Japan",
    "Kenya",
    "Kyrgyzstan",
    "Cambodia",
    "Kiribati",
    "Comoros",
    "Saint Kitts and Nevis",
    "Korea, Democratic People's Republic of",
    "Korea, Republic of",
    "Kuwait",
    "Cayman Islands",
    "Kazakhstan",
    "Lao People's Democratic Republic",
    "Lebanon",
    "Saint Lucia",
    "Liechtenstein",
    "Sri Lanka",
    "Liberia",
    "Lesotho",
    "Lithuania",
    "Luxembourg",
    "Latvia",
    "Libya",
    "Morocco",
    "Monaco",
    "Moldova, Republic of",
    "Madagascar",
    "Marshall Islands",
    "Macedonia",
    "Mali",
    "Myanmar",
    "Mongolia",
    "Macau",
    "Northern Mariana Islands",
    "Martinique",
    "Mauritania",
    "Montserrat",
    "Malta",
    "Mauritius",
    "Maldives",
    "Malawi",
    "Mexico",
    "Malaysia",
    "Mozambique",
    "Namibia",
    "New Caledonia",
    "Niger",
    "Norfolk Island",
    "Nigeria",
    "Nicaragua",
    "Netherlands",
    "Norway",
    "Nepal",
    "Nauru",
    "Niue",
    "New Zealand",
    "Oman",
    "Panama",
    "Peru",
    "French Polynesia",
    "Papua New Guinea",
    "Philippines",
    "Pakistan",
    "Poland",
    "Saint Pierre and Miquelon",
    "Pitcairn Islands",
    "Puerto Rico",
    "Palestinian Territory",
    "Portugal",
    "Palau",
    "Paraguay",
    "Qatar",
    "Reunion",
    "Romania",
    "Russian Federation",
    "Rwanda",
    "Saudi Arabia",
    "Solomon Islands",
    "Seychelles",
    "Sudan",
    "Sweden",
    "Singapore",
    "Saint Helena",
    "Slovenia",
    "Svalbard and Jan Mayen",
    "Slovakia",
    "Sierra Leone",
    "San Marino",
    "Senegal",
    "Somalia",
    "Suriname",
    "Sao Tome and Principe",
    "El Salvador",
    "Syrian Arab Republic",
    "Swaziland",
    "Turks and Caicos Islands",
    "Chad",
    "French Southern Territories",
    "Togo",
    "Thailand",
    "Tajikistan",
    "Tokelau",
    "Turkmenistan",
    "Tunisia",
    "Tonga",
    "Timor-Leste",
    "Turkey",
    "Trinidad and Tobago",
    "Tuvalu",
    "Taiwan",
    "Tanzania, United Republic of",
    "Ukraine",
    "Uganda",
    "United States Minor Outlying Islands",
    "United States",
    "Uruguay",
    "Uzbekistan",
    "Holy See (Vatican City State)",
    "Saint Vincent and the Grenadines",
    "Venezuela",
    "Virgin Islands, British",
    "Virgin Islands, U.S.",
    "Vietnam",
    "Vanuatu",
    "Wallis and Futuna",
    "Samoa",
    "Yemen",
    "Mayotte",
    "Serbia",
    "South Africa",
    "Zambia",
    "Montenegro",
    "Zimbabwe",
    "Anonymous Proxy",
    "Satellite Provider",
    "Other",
    "Aland Islands",
    "Guernsey",
    "Isle of Man",
    "Jersey",
    "Saint Barthelemy",
    "Saint Martin",
    "Bonaire, Saint Eustatius and Saba",
    "South Sudan",
    "Other",
];

#[cfg(test)]
mod tests {
    use super::*;

    fn encode_node(left: u32, right: u32) -> [u8; 6] {
        [
            (left & 0xFF) as u8,
            ((left >> 8) & 0xFF) as u8,
            ((left >> 16) & 0xFF) as u8,
            (right & 0xFF) as u8,
            ((right >> 8) & 0xFF) as u8,
            ((right >> 16) & 0xFF) as u8,
        ]
    }

    #[test]
    fn test_flag_conversion() {
        assert_eq!(country_code_to_flag("US"), "🇺🇸");
        assert_eq!(country_code_to_flag("CN"), "🇨🇳");
        assert_eq!(country_code_to_flag("DE"), "🇩🇪");
        assert_eq!(country_code_to_flag("A1"), "🌐");
        assert_eq!(country_code_to_flag("--"), "🌐");
    }

    #[test]
    fn test_local_and_invalid_addresses() {
        for addr in [
            "192.168.1.5",
            "10.0.0.1",
            "127.0.0.1",
            "::1",
            "fe80::1",
            "fd12:3456:789a::1",
            "::ffff:192.168.1.10",
        ] {
            let info = lookup_ip(addr);
            assert_eq!(info.code, "LAN", "expected LAN for {addr}");
            assert_eq!(info.flag, "🏠", "expected home flag for {addr}");
        }

        let bad = lookup_ip("not-an-ip");
        assert_eq!(bad.code, "--");
        assert_eq!(bad.flag, "🌐");
    }

    #[test]
    fn test_synthetic_geoip_v4_and_v6_binary_trie_lookup() {
        let us_id = COUNTRY_CODES.iter().position(|&c| c == "US").unwrap() as u32;
        let cn_id = COUNTRY_CODES.iter().position(|&c| c == "CN").unwrap() as u32;
        let de_id = COUNTRY_CODES.iter().position(|&c| c == "DE").unwrap() as u32;

        // Node 0: bit 0 == 0 -> node 1, bit 0 == 1 -> DE leaf
        // Node 1: bit 1 == 0 -> US leaf, bit 1 == 1 -> CN leaf
        let mut trie = Vec::new();
        trie.extend_from_slice(&encode_node(1, COUNTRY_BEGIN + de_id));
        trie.extend_from_slice(&encode_node(COUNTRY_BEGIN + us_id, COUNTRY_BEGIN + cn_id));

        // 8.8.8.8 starts with bits 00... -> US
        assert_eq!(
            lookup_v4_id(&trie, Ipv4Addr::new(8, 8, 8, 8)),
            Some(us_id as usize)
        );
        // 114.114.114.114 (0x72) starts with bits 01... -> CN
        assert_eq!(
            lookup_v4_id(&trie, Ipv4Addr::new(114, 114, 114, 114)),
            Some(cn_id as usize)
        );
        // 198.51.100.1 (0xc6) starts with bit 1... -> DE
        assert_eq!(
            lookup_v4_id(&trie, Ipv4Addr::new(198, 51, 100, 1)),
            Some(de_id as usize)
        );

        // IPv6 uses the same MSB-first 24-bit node layout
        assert_eq!(
            lookup_v6_id(&trie, "2001:db8::1".parse().unwrap()),
            Some(us_id as usize)
        );
        assert_eq!(
            lookup_v6_id(&trie, "4001:db8::1".parse().unwrap()),
            Some(cn_id as usize)
        );
        assert_eq!(
            lookup_v6_id(&trie, "8001:db8::1".parse().unwrap()),
            Some(de_id as usize)
        );

        // Truncated or out-of-bounds offset returns None safely instead of panicking
        let truncated = encode_node(999, COUNTRY_BEGIN + us_id);
        assert_eq!(lookup_v4_id(&truncated, Ipv4Addr::new(8, 8, 8, 8)), None);
        assert_eq!(lookup_v4_id(&[], Ipv4Addr::new(8, 8, 8, 8)), None);
    }
}
