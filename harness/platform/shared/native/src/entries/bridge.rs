// harness/platform/shared/native/src/entries/bridge.rs
// Purpose: Reaches the bridge of a run's jail (its Unix socket in the run's preview or webhook folder). That folder can
//   be written in the jail, so nothing in it is followed: a link put there in the socket's place, to a socket of this
//   computer's own (a key agent's, Docker's), is refused.
// Used by: harness/entries/terminal_words.py (its reach), src/ui/previews.rs, through lib.rs.

use std::path::PathBuf;
use std::time::Duration;

use pyo3::prelude::*;

use crate::disk;

// The bridge's socket in its folder (adapters/_shared/injail/preview_bridge.py's).
pub const SOCKET: &str = "bridge.sock";

#[cfg(unix)]
pub mod own {
    use std::io;
    use std::os::unix::fs::FileTypeExt;
    use std::os::unix::net::UnixStream;
    use std::path::Path;
    use std::time::Duration;

    use super::SOCKET;

    fn refused() -> io::Error {
        io::Error::from_raw_os_error(libc::ECONNREFUSED)
    }

    // Returns: A connection to the bridge in ``folder``, waited for at most ``limit``, made through the folder's own
    //   descriptor: its path can be longer than a socket's address may be.
    // Errors: That there is none, that it is no socket itself (a link), or that it does not answer.
    #[cfg(target_os = "linux")]
    pub fn reach(folder: &Path, limit: Option<Duration>) -> io::Result<UnixStream> {
        use std::fs::OpenOptions;
        use std::os::fd::AsRawFd;
        use std::os::unix::fs::OpenOptionsExt;

        use rustix::net::{self, AddressFamily, SocketAddrUnix, SocketFlags, SocketType, sockopt};

        let held = |path: &Path, more: i32| {
            let mut how = OpenOptions::new();
            how.read(true)
                .custom_flags(libc::O_PATH | libc::O_NOFOLLOW | more);
            how.open(path)
        };
        let inside = held(folder, libc::O_DIRECTORY)?;
        let name = format!("/proc/self/fd/{}/{SOCKET}", inside.as_raw_fd());
        let there = held(Path::new(&name), 0)?;
        if !there.metadata()?.file_type().is_socket() {
            return Err(refused());
        }
        let (family, kind) = (AddressFamily::UNIX, SocketType::STREAM);
        let stream = net::socket_with(family, kind, SocketFlags::CLOEXEC, None)?;
        // (It is what a connection to a full bridge waits by, too.)
        sockopt::set_socket_timeout(&stream, sockopt::Timeout::Send, limit)?;
        let name = format!("/proc/self/fd/{}", there.as_raw_fd());
        net::connect(&stream, &SocketAddrUnix::new(name)?)?;
        sockopt::set_socket_timeout(&stream, sockopt::Timeout::Send, None)?;
        Ok(stream.into())
    }

    #[cfg(not(target_os = "linux"))]
    pub fn reach(folder: &Path, _limit: Option<Duration>) -> io::Result<UnixStream> {
        let there = folder.join(SOCKET);
        if !there.symlink_metadata()?.file_type().is_socket() {
            return Err(refused());
        }
        UnixStream::connect(there)
    }
}

// Returns: The descriptor, the caller's own from now on, of a connection to the bridge in ``folder``, waited for at most
//   ``seconds``.
// Errors: OSError when it cannot be reached; NotImplementedError on Windows, whose Unix sockets Python opens
//   (harness.runtime.winsock_unix).
#[pyfunction]
#[pyo3(signature = (folder, seconds=None))]
fn reach(py: Python<'_>, folder: PathBuf, seconds: Option<f64>) -> PyResult<i32> {
    let limit = seconds.and_then(|s| Duration::try_from_secs_f64(s).ok());
    #[cfg(unix)]
    {
        use std::os::fd::IntoRawFd;

        let got = py.detach(|| own::reach(&folder, limit));
        let got = got.map_err(|e| disk::refused_at(&e, &folder.join(SOCKET)))?;
        Ok(got.into_raw_fd())
    }
    #[cfg(not(unix))]
    {
        let _ = (py, limit, disk::refused_at);
        let why = format!("{} is reached by Python here", folder.display());
        Err(pyo3::exceptions::PyNotImplementedError::new_err(why))
    }
}

#[pymodule(name = "bridge")]
pub mod part {
    #[pymodule_export]
    use super::reach;
}
