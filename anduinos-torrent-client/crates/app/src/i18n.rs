// SPDX-License-Identifier: GPL-3.0-or-later

use gettextrs::{gettext, TextDomain};

use crate::config;

/// Initialize gettext translations. Missing catalogs fall back to English message IDs.
pub fn init() {
    if let Err(error) = TextDomain::new(config::GETTEXT_PACKAGE)
        .codeset("UTF-8")
        .init()
    {
        eprintln!("Could not initialize torrent client translations: {error}; using English.");
    }
}

/// Translate a string using gettext.
pub fn i18n(s: &str) -> String {
    gettext(s)
}

/// Translate a template string and substitute `{key}` placeholders safely.
pub fn i18n_f(template: &str, args: &[(&str, &str)]) -> String {
    let mut out = gettext(template);
    for (key, value) in args {
        out = out.replace(&format!("{{{key}}}"), value);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::Command;

    #[test]
    fn missing_catalogs_fall_back_to_english() {
        const CHILD: &str = "ATC_I18N_TEST_CHILD";
        if std::env::var_os(CHILD).is_some() {
            init();
            assert_eq!(i18n("Torrent Client"), "Torrent Client");
            assert_eq!(
                i18n_f("Removed “{name}”", &[("name", "ubuntu.iso")]),
                "Removed “ubuntu.iso”"
            );
            return;
        }

        for (locale, language) in [
            ("hr_HR.UTF-8", "hr"),
            ("xx_XX.UTF-8", "xx"),
            ("en_US.UTF-8", "en"),
            ("C", "C"),
            ("C.UTF-8", "C"),
        ] {
            let result = Command::new(std::env::current_exe().unwrap())
                .args([
                    "--exact",
                    "i18n::tests::missing_catalogs_fall_back_to_english",
                    "--nocapture",
                ])
                .env(CHILD, "1")
                .env("LANG", locale)
                .env("LANGUAGE", language)
                .env_remove("LC_ALL")
                .env_remove("LC_MESSAGES")
                .env(
                    "XDG_DATA_DIRS",
                    std::env::temp_dir()
                        .join(format!("atc-missing-catalogs-{}", std::process::id())),
                )
                .output()
                .unwrap();
            assert!(
                result.status.success(),
                "Locale {locale} failed:\n{}\n{}",
                String::from_utf8_lossy(&result.stdout),
                String::from_utf8_lossy(&result.stderr),
            );
        }
    }
}
