// native/helpers/src/sock.rs
// Purpose: A Unix stream socket used as Python's socket module uses one with a timeout
//   (socket.socket(AF_UNIX, SOCK_STREAM) and settimeout(t)): non-blocking underneath, each
//   connect, recv and the whole of sendall waiting at most t seconds by poll(), a connect that
//   would block (a listener's full backlog) raising BlockingIOError at once as Python's does, a
//   path longer than sun_path refused as OSError, and every failure the OSError subclass Python
//   raises for its errno (TimeoutError for a wait that ran out).
// Used by: risk.rs, meter.rs, pretooluse.rs (the sign-in socket).

use crate::pyerr::{last_errno, oserror, PyErr, PyResult};
use std::time::{Duration, Instant};

// One connected socket; closed when dropped (the end of Python's ``with``).
pub struct Sock {
    fd: i32,
    timeout: Duration,
}

impl Drop for Sock {
    fn drop(&mut self) {
        unsafe {
            libc::close(self.fd);
        }
    }
}

// Returns: The poll() timeout in milliseconds until ``deadline``, rounded up as Python rounds it.
fn ms_until(deadline: Instant) -> i32 {
    let left = deadline.saturating_duration_since(Instant::now());
    let ms = (left.as_nanos() + 999_999) / 1_000_000;
    ms.min(i32::MAX as u128) as i32
}

// Waits until ``fd`` is ready for ``events`` or ``deadline`` passes. Errors: TimeoutError.
fn wait(fd: i32, events: i16, deadline: Instant) -> PyResult<()> {
    loop {
        let mut p = libc::pollfd { fd, events, revents: 0 };
        let n = unsafe { libc::poll(&mut p, 1, ms_until(deadline)) };
        if n > 0 {
            return Ok(());
        }
        if n == 0 {
            return Err(PyErr::new("TimeoutError", "timed out"));
        }
        let e = last_errno();
        if e != libc::EINTR {
            return Err(oserror(e, None));
        }
    }
}

// Returns: A socket connected to the Unix socket at ``path`` (bytes, as os.fsencode gives),
//   ``timeout`` seconds for each operation.
pub fn connect(path: &[u8], timeout: f64) -> PyResult<Sock> {
    let mut addr: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    if path.len() > addr.sun_path.len() {
        return Err(PyErr::new("OSError", "AF_UNIX path too long"));
    }
    let fd = unsafe { libc::socket(libc::AF_UNIX, libc::SOCK_STREAM, 0) };
    if fd < 0 {
        return Err(oserror(last_errno(), None));
    }
    let sock = Sock { fd, timeout: Duration::from_secs_f64(timeout) };
    unsafe {
        libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC);
        let fl = libc::fcntl(fd, libc::F_GETFL);
        libc::fcntl(fd, libc::F_SETFL, fl | libc::O_NONBLOCK);
    }
    addr.sun_family = libc::AF_UNIX as libc::sa_family_t;
    for (i, b) in path.iter().enumerate() {
        addr.sun_path[i] = *b as libc::c_char;
    }
    let len = (std::mem::size_of::<libc::sa_family_t>() + path.len()) as libc::socklen_t;
    #[cfg(target_os = "macos")]
    {
        addr.sun_len = len as u8;
    }
    let deadline = Instant::now() + sock.timeout;
    loop {
        let r = unsafe { libc::connect(fd, &addr as *const _ as *const libc::sockaddr, len) };
        if r == 0 {
            return Ok(sock);
        }
        let e = last_errno();
        if e == libc::EINTR {
            continue;
        }
        if e == libc::EINPROGRESS {
            wait(fd, libc::POLLOUT, deadline)?;
            let mut err: libc::c_int = 0;
            let mut l = std::mem::size_of::<libc::c_int>() as libc::socklen_t;
            unsafe {
                libc::getsockopt(fd, libc::SOL_SOCKET, libc::SO_ERROR,
                                 &mut err as *mut _ as *mut libc::c_void, &mut l);
            }
            return if err == 0 { Ok(sock) } else { Err(oserror(err, None)) };
        }
        return Err(oserror(e, None));
    }
}

impl Sock {
    // Sends all of ``data`` (socket.sendall: the timeout bounds the whole of it).
    pub fn sendall(&self, mut data: &[u8]) -> PyResult<()> {
        let deadline = Instant::now() + self.timeout;
        while !data.is_empty() {
            wait(self.fd, libc::POLLOUT, deadline)?;
            let n = unsafe { libc::send(self.fd, data.as_ptr() as *const libc::c_void,
                                        data.len(), 0) };
            if n < 0 {
                let e = last_errno();
                if e == libc::EINTR || e == libc::EAGAIN {
                    continue;
                }
                return Err(oserror(e, None));
            }
            data = &data[n as usize..];
        }
        Ok(())
    }

    // Returns: Up to ``max`` bytes received (socket.recv; empty at the end of the stream).
    pub fn recv(&self, max: usize) -> PyResult<Vec<u8>> {
        let deadline = Instant::now() + self.timeout;
        let mut buf = vec![0u8; max];
        loop {
            wait(self.fd, libc::POLLIN, deadline)?;
            let n = unsafe { libc::recv(self.fd, buf.as_mut_ptr() as *mut libc::c_void, max, 0) };
            if n < 0 {
                let e = last_errno();
                if e == libc::EINTR || e == libc::EAGAIN {
                    continue;
                }
                return Err(oserror(e, None));
            }
            buf.truncate(n as usize);
            return Ok(buf);
        }
    }
}
