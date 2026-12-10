# Relay / ovpn-pin

For the isolated Xray/Cloudflare Patt experiment, see [Cloudflare / Patt diagnostic](docs/patt-diagnostic.md).

![Relay network banner](docs/relay-banner.png)

[English](README.md) · [فارسی](README.fa.md)

## Choose your setup

| Your computer | Start here |
| --- | --- |
| Windows 10/11, 64-bit | [Install the Relay app](#windows-relay-app) |
| Linux | [Install the `ovpn` command](#linux) |

You need an account with a supported VPN provider. The download does not include an account or password. For the Windows app, use Surfshark or Windscribe. The Linux steps below use the Surfshark OpenVPN configs included in this repository; you can also put your own provider's `.ovpn` files in `configs/`.

## Windows: Relay app

### 1. Download the app

1. Open the [latest GitHub release](https://github.com/120hdd/ovpn-pin/releases/latest).
2. Under **Assets**, download the file named `Relay-windows-x64-….zip`. Download the matching `.zip.sha256` file if you want to check the download. Do not choose **Source code**: that is the repository, not the ready-to-run app.
3. In File Explorer, right-click the ZIP and choose **Extract All**. Open the extracted folder that contains `Relay.exe`. Keep its contents together.

No Git, Python, or installer is needed for this route.

<details>
<summary>Optional: check the ZIP before opening it</summary>

Put the ZIP and its `.sha256` file in the same folder. Open PowerShell in that folder and run:

```powershell
Get-FileHash .\Relay-windows-x64-*.zip -Algorithm SHA256
Get-Content .\Relay-windows-x64-*.zip.sha256
```

The two long hashes should match. Windows may show a SmartScreen warning because the app is not code-signed; check the release and checksum before choosing **More info → Run anyway**.

</details>

### 2. Add your account

1. Double-click `Relay.exe` in the extracted folder.
2. Click the gear icon, then open **Accounts** and choose **Add an account**.
3. Choose a provider:
   - **Surfshark:** enter the **service username and password** from Surfshark's manual setup page. Your usual login email is not the service username.
   - **Windscribe:** sign in with your Windscribe account and complete the prompt shown by the app.
4. Under **Connect through**, select the provider you just added. The release includes a few starter configs whose IPs are already pinned. Follow the next step to fetch and pin a larger or newer set.

### 3. Pin the IPs in your configs

Do this when you fetch new servers or add your own `.ovpn` files. A downloaded config usually names a server by hostname. Pinning looks up its public IP and writes a separate config with that IP in the `remote` line. Connect using the **pinned copy**, not the downloaded original.

1. In **Settings → Accounts**, click **Get servers** or **Update servers** on your provider's card. This downloads the provider's `.ovpn` configs. If you already have `.ovpn` files, keep them together in a folder instead.
2. Open **Settings → Servers → Pin them to real addresses**. Check **From**: it must point to the folder containing those original `.ovpn` files. Use **Change…** if it points somewhere else. The screen shows how many configs are waiting.
3. Under **Over**, choose **Straight out** if you have no local proxy. If DNS-over-HTTPS does not work directly and you already run a local HTTP proxy, choose **Through a proxy** and enter its actual port beside `127.0.0.1`. This proxy is used for the lookup only.
4. Leave **Into** on the default `pinned` folder. Leave the address check on, then click **Pin** and wait for **Done**. Check that it says files were written; a config with several public IPs can produce several pinned copies. The originals stay untouched.
5. The default `pinned` folder joins Relay's server list automatically. If you chose another **Into** folder, click **Connect through these** when the run finishes.

If **Pin** is disabled, check that **From** contains `.ovpn` files and, when using **Through a proxy**, that the proxy is running on the port shown. If the run writes zero files, read the reason beside the configs before continuing.

### 4. Connect

1. Close Settings and leave the route set to **Provider**.
2. Choose an **Exit location**, or leave **Whichever answers first** selected.
3. Click **Connect**. When connected, the **Seen as** address should appear.
4. Click **Disconnect** when finished.

**Kill switch.** *Block internet if the connection drops* is on by default (**Settings → Connection**). If the connection drops, nothing goes out on your normal line until you reconnect or press **Disconnect**. In Tunnel mode, if `sing-box.exe` itself stops (a crash, or an antivirus removing it), Windows Firewall takes over and blocks the internet for everything except Relay, until Relay reconnects, you press **Disconnect**, or Relay is opened again. Lifting that block needs administrator approval (one UAC prompt).

**Internet only through Relay (the lock).** Off by default; it is under the kill switch. With it on, this PC is kept offline whenever Relay is not connected: from Windows starting until you connect, after **Disconnect**, and after Relay is quit or crashes. Opening Relay does not lift it. There are two ways out: connect, or turn the lock off. Turning it on or off needs administrator approval (one UAC prompt each time), and turning it off puts your firewall settings back as they were.

**Iranian sites straight out.** In **Settings → Split tunnelling**, the Iran switch sends Iranian destinations on your normal line and everything else through the exit. A name the list does not know is also looked up on your line, and goes straight when it answers with an Iranian address, unless your DNS is one of the Iranian proxy-DNS services (Shecan, 403, Begzar, Electro, Radar), whose answers say nothing about where a site really is.

Relay keeps account data and settings in `%LOCALAPPDATA%\Relay`. You can move the extracted app folder later without moving those settings.

### If it does not connect

- Check the account in **Settings → Accounts**. Surfshark needs its service credentials.
- If the server list is empty, fetch the provider's configs in **Accounts**, then pin them in **Settings → Servers** as described above.
- If Windows still points to a proxy after an unexpected shutdown, open Relay again and disconnect; it restores the previous system proxy setting.

### If the internet stays blocked after Relay is gone

Opening Relay again lifts the kill switch's firewall block. It does not lift the lock (*Internet only through Relay*): for that, turn the lock off in **Settings**, and do it before removing Relay. If Relay is no longer on this computer, lift either one by hand: open PowerShell **as administrator** and run the two blocks below. The first removes Relay's own filters and says how many it found (none is fine); if one cannot be removed it stops and says so, which usually means this PowerShell is not running as administrator. The second puts Windows Firewall back.

```powershell
$wfp = Add-Type -PassThru -Namespace RelayManual -Name Wfp -MemberDefinition @'
[DllImport("fwpuclnt.dll")] public static extern uint FwpmEngineOpen0(IntPtr server, uint authn, IntPtr identity, IntPtr session, out IntPtr engine);
[DllImport("fwpuclnt.dll")] public static extern uint FwpmFilterDeleteByKey0(IntPtr engine, ref Guid key);
[DllImport("fwpuclnt.dll")] public static extern uint FwpmEngineClose0(IntPtr engine);
'@
$engine = [IntPtr]::Zero
if ($wfp::FwpmEngineOpen0([IntPtr]::Zero, [uint32]::MaxValue, [IntPtr]::Zero, [IntPtr]::Zero, [ref]$engine) -ne 0) { throw 'Could not open the Windows filtering engine.' }
$removed = 0
$stuck = 0
foreach ($i in 0..63) {
    [Guid]$key = '6d0a1c5e-3b7f-4e52-b0{0:x2}-0052656c6179' -f $i
    $code = $wfp::FwpmFilterDeleteByKey0($engine, [ref]$key)
    if ($code -eq 0) { $removed++ } elseif ($code -ne 2150760451 -and $code -ne 2150760456) { $stuck++ }
}
[void]$wfp::FwpmEngineClose0($engine)
if ($stuck) { throw "$stuck of Relay's filters could not be removed. Is this PowerShell running as administrator?" }
Remove-Item -LiteralPath 'HKLM:\SOFTWARE\Relay\Hold' -Recurse -ErrorAction SilentlyContinue
"Removed $removed of Relay's filters."
```

```powershell
Set-NetFirewallProfile -Profile Domain,Private,Public -DefaultOutboundAction NotConfigured
Remove-NetFirewallRule -Group 'Relay kill switch' -ErrorAction SilentlyContinue
Remove-Item 'HKLM:\SOFTWARE\Relay\KillSwitch' -Recurse -ErrorAction SilentlyContinue
```

(Relay saves your previous firewall setting under that registry key and normally puts it back exactly; `NotConfigured` is the Windows default. The lock is a value in the same key, so removing the key turns the lock off as well. If this PC blocked outbound traffic by default before Relay, set that again in your firewall manager afterwards.)

For the Windows PowerShell tools, see [windows/README.md](windows/README.md). For app build and advanced settings, see [app/README.md](app/README.md).

## Linux

The commands below are for Ubuntu or Debian. On another distribution, install the equivalent packages: Git, curl, OpenVPN, and iproute2. Run the commands in a terminal.

### 1. Install the required packages

```bash
sudo apt update
sudo apt install git curl openvpn iproute2 nano
```

### 2. Get the files

**With Git:**

```bash
git clone https://github.com/120hdd/ovpn-pin.git
cd ovpn-pin
```

**Without Git:** open the [repository page](https://github.com/120hdd/ovpn-pin), click **Code → Download ZIP**, and extract it. In your file manager, open the extracted `ovpn-pin-main` folder, right-click an empty area, and choose **Open in Terminal**. All remaining commands assume the terminal is in that folder. Keep the folder after setup: the installed command points back to it.

### 3. Add your VPN credentials

The included configs are Surfshark configs. Copy the example file, make it private, and edit the two values at its top:

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

```ini
OVPN_USER=your-service-username
OVPN_PASS=your-service-password
```

Save in nano with **Ctrl+O**, **Enter**, then **Ctrl+X**. Use the Surfshark *service* credentials from its manual setup page, not your account email. If you have another provider's `.ovpn` files, copy them into `configs/` first and use the credentials that provider gives for OpenVPN.

### 4. Install the command and pin the configs

```bash
bash linux/ovpn install
```

This adds `ovpn` to `~/.local/bin`. The installer prints a PATH command if this terminal cannot find `ovpn` yet. You can keep using `./linux/ovpn` from the repository instead.

1. Make sure your original `.ovpn` files are in `configs/`. The repository already includes Surfshark files. Do not connect with these originals yet.
2. Run the pin command:

   ```bash
   ./linux/ovpn pin
   ```

3. Wait for the result. The command looks up each server over DNS-over-HTTPS, rejects non-public answers, and writes copies into `pinned/` with the public IP in each `remote` line. It can write up to four IP-specific copies per original config. It never edits `configs/`.
4. Check that files were created before connecting:

   ```bash
   ls pinned/*.ovpn | head
   grep '^remote ' pinned/*.ovpn | head
   ```

   The second command should show IP addresses after `remote`, not server hostnames. If no files were written, read the pin command's error. If DNS-over-HTTPS is blocked and you already have a local HTTP proxy, retry with `./linux/ovpn pin --proxy http://127.0.0.1:10808`, replacing the port with yours.

### 5. Connect and disconnect

```bash
./linux/ovpn connect
```

Pick a number from the displayed list. Enter your Linux password when `sudo` asks; OpenVPN needs administrator access to create the tunnel. Then:

```bash
./linux/ovpn status
./linux/ovpn stop
```

In a new terminal, `ovpn connect`, `ovpn status`, and `ovpn stop` work from anywhere if `~/.local/bin` is on your PATH.

### If it does not connect

- If the saved addresses are old, run `./linux/ovpn sync` and try again.
- If OpenVPN rejects the login, check the two values in `.env`, then run `./linux/ovpn pin` again.
- If `ovpn: command not found`, open a new terminal or use `./linux/ovpn` while in the repository folder.

More commands and Linux options: [linux/README.md](linux/README.md).

## Set up a tunnel of your own

The isolated [PattN reference A/B diagnostic](docs/patt-reference-ab.md)
compares the actual PattN Xray engine with the official-Xray baseline before
testing this project's diagnostic endpoint.

This is optional. First complete the Windows or Linux setup above. In the Windows app, open **Settings → Your own tunnel** and follow its server setup instructions. You will need a server and a domain; the server installer prints the values to enter in Relay. The equivalent Linux commands are in [linux/README.md](linux/README.md#the-proxy-and-your-own-tunnel).
