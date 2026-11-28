use std::mem::size_of;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicBool, Ordering};
use windows::Win32::Foundation::HWND;
use windows::Win32::UI::Shell::{
    NIF_ICON, NIF_INFO, NIF_MESSAGE, NIF_SHOWTIP, NIF_TIP, NIIF_INFO, NIM_ADD, NIM_DELETE,
    NIM_MODIFY, NIM_SETVERSION, NOTIFYICON_VERSION_4, NOTIFYICONDATAW, Shell_NotifyIconW,
};
use windows::Win32::UI::WindowsAndMessaging::{HICON, IDI_APPLICATION, LoadIconW, WM_APP};

pub(super) const WM_TRAY_ICON: u32 = WM_APP + 1;

const TRAY_ICON_ID: u32 = 1;

static TRAY_ICON_CREATED: AtomicBool = AtomicBool::new(false);

const ACTIVE_ICO: &[u8] = include_bytes!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../assets/keyzen.ico"
));
const PAUSED_ICO: &[u8] = include_bytes!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../assets/keyzen-paused.ico"
));

/// Icon handles live for the whole process; the shell copies them on every update.
static ACTIVE_ICON: OnceLock<usize> = OnceLock::new();
static PAUSED_ICON: OnceLock<usize> = OnceLock::new();

/// Adds the icon once. `force_restore` re-registers it even when the flag says it
/// already exists, which is required after Explorer restarts and drops every icon.
pub(super) fn try_add_tray_icon(hwnd: HWND, paused: bool, force_restore: bool) -> bool {
    if !force_restore && TRAY_ICON_CREATED.load(Ordering::SeqCst) {
        return true;
    }

    let Some(icon) = tray_icon(paused) else {
        tracing::warn!(
            target: "keyzen_win::lifecycle",
            "failed to load tray icon"
        );
        return false;
    };
    let mut data = base_notify_data(hwnd);
    data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP;
    data.uCallbackMessage = WM_TRAY_ICON;
    data.hIcon = icon;
    fill_wide(&mut data.szTip, tooltip(paused));

    if !unsafe { Shell_NotifyIconW(NIM_ADD, &data) }.as_bool() {
        TRAY_ICON_CREATED.store(false, Ordering::SeqCst);
        tracing::warn!(
            target: "keyzen_win::lifecycle",
            error = %std::io::Error::last_os_error(),
            "failed to register tray icon"
        );
        return false;
    }
    TRAY_ICON_CREATED.store(true, Ordering::SeqCst);
    data.Anonymous.uVersion = NOTIFYICON_VERSION_4;
    if !unsafe { Shell_NotifyIconW(NIM_SETVERSION, &data) }.as_bool() {
        tracing::warn!(
            target: "keyzen_win::lifecycle",
            error = %std::io::Error::last_os_error(),
            "failed to set tray icon notification version"
        );
    }
    true
}

pub(super) fn delete_tray_icon(hwnd: HWND) {
    if !TRAY_ICON_CREATED.swap(false, Ordering::SeqCst) {
        return;
    }
    let data = base_notify_data(hwnd);
    let _ = unsafe { Shell_NotifyIconW(NIM_DELETE, &data) };
}

/// Shows the paused or active icon and tooltip.
pub(super) fn update_state(hwnd: HWND, paused: bool) {
    let mut data = base_notify_data(hwnd);
    data.uFlags = NIF_TIP | NIF_SHOWTIP;
    if let Some(icon) = tray_icon(paused) {
        data.uFlags |= NIF_ICON;
        data.hIcon = icon;
    }
    fill_wide(&mut data.szTip, tooltip(paused));
    let _ = unsafe { Shell_NotifyIconW(NIM_MODIFY, &data) };
}

pub(super) fn show_notification(hwnd: HWND, message: &str) {
    let mut data = base_notify_data(hwnd);
    data.uFlags = NIF_INFO;
    data.dwInfoFlags = NIIF_INFO;
    fill_wide(&mut data.szInfoTitle, "KeyZen");
    fill_wide(&mut data.szInfo, message);
    let _ = unsafe { Shell_NotifyIconW(NIM_MODIFY, &data) };
}

fn tray_icon(paused: bool) -> Option<HICON> {
    let (cache, ico) = if paused {
        (&PAUSED_ICON, PAUSED_ICO)
    } else {
        (&ACTIVE_ICON, ACTIVE_ICO)
    };
    let handle = *cache.get_or_init(|| {
        let size = small_icon_size();
        match icon_from_ico(ico, size) {
            Some(handle) => handle,
            None => {
                tracing::warn!(
                    target: "keyzen_win::lifecycle",
                    error = %std::io::Error::last_os_error(),
                    size,
                    "failed to create embedded tray icon; using the default icon"
                );
                unsafe { LoadIconW(None, IDI_APPLICATION) }
                    .map(|icon| icon.0 as usize)
                    .unwrap_or(0)
            }
        }
    });
    (handle != 0).then_some(HICON(handle as *mut _))
}

fn small_icon_size() -> i32 {
    use windows_sys::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_CXSMICON};

    match unsafe { GetSystemMetrics(SM_CXSMICON) } {
        size if size > 0 => size,
        _ => 16,
    }
}

/// Creates an icon from the frame of an `.ico` file that best fits `size`.
fn icon_from_ico(ico: &[u8], size: i32) -> Option<usize> {
    use windows_sys::Win32::UI::WindowsAndMessaging::{CreateIconFromResourceEx, LR_DEFAULTCOLOR};

    let frame = best_ico_frame(ico, size)?;
    let handle = unsafe {
        CreateIconFromResourceEx(
            frame.as_ptr(),
            frame.len() as u32,
            1,
            0x0003_0000,
            size,
            size,
            LR_DEFAULTCOLOR,
        )
    };
    (!handle.is_null()).then_some(handle as usize)
}

/// Picks the smallest frame at least `size` pixels wide, else the largest one.
fn best_ico_frame(ico: &[u8], size: i32) -> Option<&[u8]> {
    let u16_at = |at: usize| Some(u16::from_le_bytes(ico.get(at..at + 2)?.try_into().ok()?));
    let u32_at = |at: usize| Some(u32::from_le_bytes(ico.get(at..at + 4)?.try_into().ok()?));
    if u16_at(0)? != 0 || u16_at(2)? != 1 {
        return None;
    }

    let mut best: Option<(i32, usize, usize)> = None;
    for index in 0..usize::from(u16_at(4)?) {
        let entry = 6 + index * 16;
        let width = match *ico.get(entry)? {
            0 => 256,
            width => i32::from(width),
        };
        let len = u32_at(entry + 8)? as usize;
        let offset = u32_at(entry + 12)? as usize;
        let better = match best {
            None => true,
            Some((current, _, _)) if current < size => width > current,
            Some((current, _, _)) => width >= size && width < current,
        };
        if better {
            best = Some((width, offset, len));
        }
    }
    let (_, offset, len) = best?;
    ico.get(offset..offset.checked_add(len)?)
}

fn base_notify_data(hwnd: HWND) -> NOTIFYICONDATAW {
    NOTIFYICONDATAW {
        cbSize: size_of::<NOTIFYICONDATAW>() as u32,
        hWnd: hwnd,
        uID: TRAY_ICON_ID,
        ..Default::default()
    }
}

fn tooltip(paused: bool) -> &'static str {
    if paused { "KeyZen (Paused)" } else { "KeyZen" }
}

fn fill_wide<const N: usize>(target: &mut [u16; N], value: &str) {
    target.fill(0);
    for (slot, code_unit) in target
        .iter_mut()
        .take(N.saturating_sub(1))
        .zip(value.encode_utf16())
    {
        *slot = code_unit;
    }
}

#[cfg(test)]
mod tests {
    use super::{ACTIVE_ICO, PAUSED_ICO, best_ico_frame};

    fn frame_width(ico: &[u8], size: i32) -> usize {
        let frame = best_ico_frame(ico, size).expect("frame");
        if frame.starts_with(b"\x89PNG") {
            u32::from_be_bytes(frame[16..20].try_into().unwrap()) as usize
        } else {
            i32::from_le_bytes(frame[4..8].try_into().unwrap()) as usize
        }
    }

    #[test]
    fn picks_matching_or_next_larger_frame() {
        for ico in [ACTIVE_ICO, PAUSED_ICO] {
            assert_eq!(frame_width(ico, 16), 16);
            assert_eq!(frame_width(ico, 24), 24);
            assert_eq!(frame_width(ico, 28), 32);
            assert_eq!(frame_width(ico, 512), 256);
        }
    }

    #[test]
    fn rejects_non_icon_data() {
        assert!(best_ico_frame(b"not an icon", 16).is_none());
        assert!(best_ico_frame(&[], 16).is_none());
    }
}
