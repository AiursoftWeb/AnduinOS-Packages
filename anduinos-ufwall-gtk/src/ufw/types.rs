use std::fmt;

/// Firewall default policy.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Policy {
    Allow,
    Deny,
    Reject,
}

impl Policy {
    pub fn from_str(s: &str) -> Option<Self> {
        match s.to_lowercase().as_str() {
            "allow" => Some(Self::Allow),
            "deny" | "drop" => Some(Self::Deny),
            "reject" => Some(Self::Reject),
            _ => None,
        }
    }

    pub fn as_ufw_arg(&self) -> &'static str {
        match self {
            Self::Allow => "allow",
            Self::Deny => "deny",
            Self::Reject => "reject",
        }
    }

    pub fn index(&self) -> u32 {
        match self {
            Self::Deny => 0,
            Self::Allow => 1,
            Self::Reject => 2,
        }
    }

    pub fn from_index(idx: u32) -> Self {
        match idx {
            0 => Self::Deny,
            1 => Self::Allow,
            2 => Self::Reject,
            _ => Self::Deny,
        }
    }
}

impl fmt::Display for Policy {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Allow => write!(f, "Allow"),
            Self::Deny => write!(f, "Deny"),
            Self::Reject => write!(f, "Reject"),
        }
    }
}

/// Rule action (superset of Policy, includes Limit).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    Allow,
    Deny,
    Reject,
    Limit,
}

impl Action {
    pub fn from_str(s: &str) -> Option<Self> {
        match s.to_lowercase().as_str() {
            "allow" => Some(Self::Allow),
            "deny" => Some(Self::Deny),
            "reject" => Some(Self::Reject),
            "limit" => Some(Self::Limit),
            _ => None,
        }
    }

    pub fn as_ufw_arg(&self) -> &'static str {
        match self {
            Self::Allow => "allow",
            Self::Deny => "deny",
            Self::Reject => "reject",
            Self::Limit => "limit",
        }
    }

    pub fn index(&self) -> u32 {
        match self {
            Self::Deny => 0,
            Self::Allow => 1,
            Self::Reject => 2,
            Self::Limit => 3,
        }
    }

    pub fn from_index(idx: u32) -> Self {
        match idx {
            0 => Self::Deny,
            1 => Self::Allow,
            2 => Self::Reject,
            3 => Self::Limit,
            _ => Self::Deny,
        }
    }
}

impl fmt::Display for Action {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Allow => write!(f, "ALLOW"),
            Self::Deny => write!(f, "DENY"),
            Self::Reject => write!(f, "REJECT"),
            Self::Limit => write!(f, "LIMIT"),
        }
    }
}

/// Traffic direction.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Direction {
    In,
    Out,
}

impl Direction {
    pub fn from_str(s: &str) -> Option<Self> {
        match s.to_lowercase().as_str() {
            "in" => Some(Self::In),
            "out" => Some(Self::Out),
            _ => None,
        }
    }

    pub fn as_ufw_arg(&self) -> &'static str {
        match self {
            Self::In => "in",
            Self::Out => "out",
        }
    }

    /// Direction keyword required by `ufw default <policy> <direction>`.
    pub fn as_ufw_default_arg(&self) -> &'static str {
        match self {
            Self::In => "incoming",
            Self::Out => "outgoing",
        }
    }

    pub fn index(&self) -> u32 {
        match self {
            Self::In => 0,
            Self::Out => 1,
        }
    }
}

impl fmt::Display for Direction {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::In => write!(f, "IN"),
            Self::Out => write!(f, "OUT"),
        }
    }
}

/// Network protocol.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Protocol {
    Tcp,
    Udp,
    Both,
}

impl Protocol {


    pub fn as_ufw_arg(&self) -> Option<&'static str> {
        match self {
            Self::Tcp => Some("tcp"),
            Self::Udp => Some("udp"),
            Self::Both => None, // don't append /proto
        }
    }



    pub fn index(&self) -> u32 {
        match self {
            Self::Both => 0,
            Self::Tcp => 1,
            Self::Udp => 2,
        }
    }

    pub fn from_index(idx: u32) -> Self {
        match idx {
            0 => Self::Both,
            1 => Self::Tcp,
            2 => Self::Udp,
            _ => Self::Both,
        }
    }
}

/// A single UFW firewall rule.
#[derive(Debug, Clone)]
pub struct UfwRule {
    /// Rule number (1-indexed, for deletion).
    pub number: u32,
    /// Port, port range, or app name (e.g. "80", "443/tcp", "Nginx Full").
    pub port: String,
    /// The rule action.
    pub action: Action,
    /// Traffic direction.
    pub direction: Direction,
    /// Source address (e.g. "Anywhere", "192.168.1.0/24").
    pub from: String,
    /// Destination address.
    pub to: String,
    /// Whether this is an IPv6 rule.
    pub v6: bool,
    /// Optional network interface restriction (e.g. "eth0").
    pub interface: Option<String>,
    /// Optional UFW rule comment (trailing `# ...`).
    pub comment: Option<String>,
}

impl UfwRule {
    /// Display title: port number, service name, or IP address.
    pub fn title(&self) -> String {
        if !self.port.is_empty() {
            // Port-based rule
            if self.v6 {
                format!("{} (v6)", self.port)
            } else {
                self.port.clone()
            }
        } else if self.to != "Anywhere" && !self.to.is_empty() {
            // Address-based: outbound deny/allow to <IP>
            if self.v6 {
                format!("{} (v6)", self.to)
            } else {
                self.to.clone()
            }
        } else if self.from != "Anywhere" {
            // Address-based: inbound deny/allow from <IP>
            if self.v6 {
                format!("{} (v6)", self.from)
            } else {
                self.from.clone()
            }
        } else {
            String::new()
        }
    }

    /// Human-readable subtitle for display in the rule list.
    pub fn subtitle(&self) -> String {
        let dir = &self.direction;
        let action = &self.action;
        if !self.port.is_empty() {
            // Port-based
            if self.from == "Anywhere" || self.from == "Anywhere (v6)" {
                format!("{action} {dir}")
            } else {
                format!("{action} {dir} from {}", self.from)
            }
        } else if self.to != "Anywhere" && !self.to.is_empty() {
            // Address-based: deny out to <IP>
            format!("{action} {dir} to {}", self.to)
        } else if self.from != "Anywhere" {
            // Address-based: deny in from <IP>
            format!("{action} {dir} from {}", self.from)
        } else {
            format!("{action} {dir}")
        }
    }
}

/// Complete UFW status snapshot.
#[derive(Debug, Clone)]
pub struct UfwStatus {
    /// Whether the firewall is active.
    pub active: bool,
    /// Default policy for incoming traffic.
    pub default_incoming: Policy,
    /// Default policy for outgoing traffic.
    pub default_outgoing: Policy,
    /// Currently configured rules.
    pub rules: Vec<UfwRule>,
    /// Logging level (e.g. "off", "low", "medium", "high", "full").
    pub logging: String,
}

impl Default for UfwStatus {
    fn default() -> Self {
        Self {
            active: false,
            default_incoming: Policy::Deny,
            default_outgoing: Policy::Allow,
            rules: Vec::new(),
            logging: "off".to_string(),
        }
    }
}

/// Local mDNS discovery state managed by Avahi.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MdnsState {
    /// Whether the Avahi systemd unit exists on this system.
    pub available: bool,
    /// Whether discovery is allowed to start now or at boot.
    pub enabled: bool,
    /// Whether the daemon is currently running.
    pub active: bool,
}

/// An application profile from /etc/ufw/applications.d/.
#[derive(Debug, Clone)]
pub struct AppProfile {
    /// Profile name (section header, e.g. "Nginx Full").
    pub name: String,
    /// Human-readable title.
    pub title: String,
    /// Description of the application.
    pub description: String,
    /// Port specification (e.g. "80,443/tcp").
    pub ports: String,
}

/// Parameters for adding a new firewall rule.
#[derive(Debug, Clone)]
pub struct RuleParams {
    /// Port number, range, or service name.
    pub port: String,
    /// Rule action.
    pub action: Action,
    /// Traffic direction (None = both/default In).
    pub direction: Option<Direction>,
    /// Protocol (None = both).
    pub protocol: Option<Protocol>,
    /// Source IP/subnet (None = Anywhere).
    pub from: Option<String>,
    /// Destination IP/subnet (None = any).
    pub to: Option<String>,
    /// Network interface to bind to (e.g. "eth0").
    pub interface: Option<String>,
    /// Rule comment for documentation.
    pub comment: Option<String>,
    /// Insert before rule number (None = append).
    pub insert_position: Option<u32>,
}

/// Error type for UFW operations.
#[derive(Debug, Clone)]
pub struct UfwError {
    pub message: String,
}

impl fmt::Display for UfwError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for UfwError {}

impl From<String> for UfwError {
    fn from(message: String) -> Self {
        Self { message }
    }
}

impl From<std::io::Error> for UfwError {
    fn from(e: std::io::Error) -> Self {
        Self {
            message: e.to_string(),
        }
    }
}
