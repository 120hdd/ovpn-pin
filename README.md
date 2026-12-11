# Relay / ovpn-pin

![Relay network banner](docs/relay-banner.png)

[English](README.md) · [فارسی](README.fa.md)

Relay gets your Surfshark, Windscribe or NordVPN account connected on a censored internet line, where the provider's own app fails. It does not sell VPN service: you bring the account.

## Why your VPN doesn't work

Two things are usually going on.

**Your line lies about where the server is.** Every VPN server has a name, such as `de-fra.prod.surfshark.com`. Before connecting, the app asks DNS, the internet's phone book, for the number behind that name. On a censored line the phone book has been tampered with: you get a made-up address, the app dials it, and nothing answers.

**Your line recognises VPN traffic and chokes it.** Even with the right address, a standard VPN protocol such as OpenVPN is easy to pick out, so it gets blocked or slowed to a crawl.

## What Relay does about it

**It gets the real address.** Relay asks for it over an encrypted channel (DNS-over-HTTPS) that nobody in the middle can rewrite, throws away forged answers, and saves the result. This is called **pinning**, and it means nothing has to be looked up when you connect.

**It uses a door that looks like ordinary web traffic.** The same VPN servers also run an HTTPS proxy on port 443. Relay connects to that, and never sends the server's name in the clear, so from outside it looks like any other website visit. The server's certificate is still fully checked. On our own line, the same server gave 0.3 Mbit/s over OpenVPN and 99 Mbit/s this way.

In the apps all of this is automatic. You sign in and press Connect.

## Which guide is for you

| Your device | Go to |
| --- | --- |
| Windows 10 or 11, 64-bit | [Windows](#windows) |
| Android 7 or newer | [Android](#android) |
| Linux | [Linux](#linux) |
| iPhone or Mac | [iPhone and Mac](#iphone-and-mac) |

## Which account to sign in with

Any one of these is enough.

- **Surfshark:** do **not** use your email and password. On Surfshark's website, open Manual setup. You will find a long, random-looking username and password called Service credentials. Use those.
- **Windscribe:** your username (not your email) and password. It may show a small puzzle to prove you are human, and asks for your two-factor code if you have one. Free accounts work too, with fewer servers and a monthly data limit.
- **NordVPN:** a window opens with NordVPN's own login page, and you sign in there.

**Careful:** don't sign in over and over, and don't keep testing servers for no reason. Each one counts as a login, and a provider may lock an account that logs in too often.

## You need another VPN the first time

To set up the Windows or Android app, you need some other VPN or circumvention tool that already works for you:

- You cannot download the server list without it, whichever provider you use.
- With **NordVPN** and **Windscribe**, you cannot even sign in without it.

So turn it on, sign in to Relay, and wait until your servers are ready. Then turn it off and connect with Relay. You won't need it again: whenever you want to refresh the server list, just be connected through Relay.

## Windows

### Download and run

There is no installer. It is a ZIP that you extract and run.

1. Open the [downloads page](https://github.com/120hdd/ovpn-pin/releases). Windows and Android are released separately, so find the newest entry with `desktop` in its name.
2. Under its **Assets**, download `Relay-windows-x64-….zip`. Don't take **Source code**: that is the raw code, not the app.
3. Right-click the ZIP and choose **Extract All**. It will not work if you run it from inside the ZIP.
4. In the extracted folder, run `Relay.exe`. Leave the files next to it where they are.

If Windows shows a blue warning about an unknown app, click **More info**, then **Run anyway**. The app is not code-signed.

### First run

Turn on your other VPN and open Relay. It asks how you want to connect. Pick your provider and sign in. Relay then downloads the server list and pins it (the **Getting your servers ready** screen). That takes a few minutes, once per account. When it finishes, turn the other VPN off.

### Connect

Click **Connect**, or click the orb in the middle of the window. It goes to Germany until you pick something else; use **Change** to choose a country.

Once connected, **Seen as** shows the address websites see. If it differs from your own, it is working. **Disconnect** ends it.

### Proxy or Tunnel

You will find both under **Settings → Routing**:

- **Proxy** (default): Relay tells Windows to send its internet through Relay. Browsers and most programs obey; some ignore it and go straight out.
- **Tunnel:** Relay creates a virtual network card that every program has to go through. Windows asks for administrator approval.

Start with Proxy. If some program is still blocked, switch to Tunnel.

Voice calls and online games usually don't work through Relay, in either mode.

To point Telegram Desktop at Relay by hand, choose **SOCKS5**, address `127.0.0.1`, port `8877`.

### Useful settings

- **Block internet if it drops**, the kill switch (under Routing, on by default): if the connection drops, your internet is blocked so your real address doesn't leak.
- **Internet only through Relay** (off by default): a stricter version. With it on, you have no internet at all unless Relay is connected, even after a restart. If you are not sure you need it, you don't.
- **Iranian sites direct:** under **Settings → Routing**, set Split tunnel to **Except these** and turn on **Iranian sites**. Iranian sites then use your normal connection and everything else uses the VPN.
- **Proxy & sharing:** lets a phone or laptop on the same Wi-Fi use your computer's connection.
- **Multi connection:** several servers at once, each on its own port. For example, one browser in Germany and another in the Netherlands.
- **Leak protection** stops your browser from quietly revealing your real address. **Geo spoof** sets Windows' time zone to match the country you are connected to.

When a new version is out, an **Update** button appears at the top of the window.

### If it does not connect

- Try another country.
- With Surfshark, make sure you used the Service credentials and not your email.
- If signing in or downloading the server list fails, check that your other VPN is on. If it is one that only provides a proxy (v2rayN, for example), enter its port under **Settings → Proxy & sharing → Your own proxy**.

### If your whole internet is stuck off

This is usually the kill switch: it is on, the connection dropped, so it blocked the internet. Reconnect, or press **Disconnect**.

If that doesn't fix it, open **Settings** and press **Reset** next to **Reset network**. Approve the Windows administrator prompt. If you already deleted Relay and still have no internet, download it again and press the same button.

Your accounts and settings are kept in `%LOCALAPPDATA%\Relay`, so you can move the app folder anywhere without losing them.

## Android

### Install

1. On your phone, open the [downloads page](https://github.com/120hdd/ovpn-pin/releases) and find the newest entry with `android` in its name.
2. Download the file ending in `.apk` and open it.
3. Your phone will say it is not allowed to install apps from here. That is normal for an app that is not from Google Play. Allow it, go back, and tap **Install**.

### First run

Turn on your other VPN and open Relay. Pick your provider and sign in. Wait for **Getting your servers ready** to finish. Then turn the other VPN off and tap **Connect** in Relay. Android asks once whether Relay may set up a VPN connection; allow it.

There is no Proxy or Tunnel choice on a phone: every app goes through Relay. Voice calls and online games usually don't work, same as on Windows.

Tap **Change** to pick another country.

### Useful settings

- **Iranian apps direct:** under **Settings → Routing**, set Split tunnel to **Except these** and turn on **Iranian sites and apps**. Banking, ride-hailing and similar apps dislike VPNs, and this lets them use your normal connection. You can add any other app by hand.
- **If the connection drops:** under **Routing**, the **If it drops** section takes you to Android's own VPN settings. Turn on **Always-on VPN** and **Block connections without VPN**, so the phone never goes online without Relay.
- **Share this connection:** other devices can use your phone's VPN over Wi-Fi or hotspot.
- **Geo spoof:** moves your phone's location to the country you are connected to. You have to select Relay once as the mock location app in Developer options; the app walks you there.

When a new version is out, an **Update** button appears on the home screen.

### If something goes wrong

- If signing in or downloading the server list fails, check that your other VPN is on.
- If it does not connect, try another country.
- If a manual update refuses to install, uninstall the old version and install again. You will have to sign in again.

## Linux

There is no window on Linux; you use the terminal. It is only a few commands. This guide assumes Surfshark on Ubuntu or Debian.

### Set up

Install the tools you need:

```bash
sudo apt update
sudo apt install git curl openvpn iproute2 python3 nano
```

Get the files and go into the folder:

```bash
git clone https://github.com/120hdd/ovpn-pin.git
cd ovpn-pin
```

Put your username and password in a file called `.env`:

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

Fill in the first two lines with your Service credentials, not your email. Save with `Ctrl+O` and `Enter`, then exit with `Ctrl+X`.

```ini
OVPN_USER=your-service-username
OVPN_PASS=your-service-password
```

Install the command and pin the servers:

```bash
bash linux/ovpn install
./linux/ovpn pin
```

The second command takes a little while. The results go into the `pinned` folder.

### Connect

There are two ways.

**Recommended: the proxy.** This is what the apps do, and it is much faster on a censored line.

```bash
./linux/ovpn proxy connect
```

It finds a working server and listens on `127.0.0.1:8888`. Set that as your browser's proxy (HTTP or SOCKS5, either works). You stay connected while this terminal is open; `Ctrl+C` disconnects.

To send terminal commands through it too, open another terminal in the same folder and run:

```bash
eval "$(./linux/ovpn proxy env)"
```

**The other way: full OpenVPN.** The whole system goes through the VPN, but if your line chokes OpenVPN it will be very slow.

```bash
./linux/ovpn connect     # shows a list; type a server's number
./linux/ovpn status      # are you connected?
./linux/ovpn stop        # disconnect
```

When `sudo` asks for a password, it means your Linux user's password.

### If it does not connect

- Server addresses change now and then. Run `./linux/ovpn sync` and try again.
- If it says your password is wrong, check `.env`, then run `./linux/ovpn pin` again.
- If `pin` wrote nothing and you have another proxy that works, go through it (use your own port): `./linux/ovpn pin --proxy http://127.0.0.1:10808`

All the other commands are in the [full Linux guide](linux/README.md).

## iPhone and Mac

There is no app for these. But if you have a Windows PC or an Android phone running Relay, there are two ways.

### Borrow the connection over Wi-Fi

The device running Relay connects, and your iPhone gets its internet through it. Both have to be on the same Wi-Fi (or the iPhone on the Android phone's hotspot).

1. On Windows open **Settings → Proxy & sharing → Share on Wi-Fi**; on Android, **Settings → Share this connection**. Set a password and turn it on. Relay shows you an address and a port.
2. On the iPhone open **Settings → Wi-Fi**, tap `(i)` next to the network, then **Configure Proxy → Manual**.
3. Enter the address and port, turn on **Authentication**, and enter the password. For the username, Windows accepts anything; Android needs `relay`.

Turn the proxy off again when you leave that network, or the iPhone will have no internet.

### Give another app a file

In Relay open **Export for phones**, pick some servers (12 at most) and save the `.json` file. Import it on your iPhone or Mac with an app such as sing-box or Hiddify. This way the other device doesn't need to stay on.

**Don't hand that file to just anyone.** Your account's username and password are inside it.

## Set up a tunnel of your own

This is optional; skip it if everything works. It helps when, for example, your uploads are very slow or stall. You put a server of your own in the middle: you connect to your server, and your server connects to the VPN.

You need an Ubuntu or Debian server you have root access to. In the Windows or Android app, open **Settings → Upstream relay server**. It shows a ready-made command to run on your server. At the end the server prints a key; paste it into the same screen.

On Linux, see [the proxy and your own tunnel](linux/README.md#the-proxy-and-your-own-tunnel).

## More reading

- [Windows PowerShell tools](windows/README.md)
- [Windows app internals and building it](app/README.md)
- [Linux](linux/README.md)
- [Privacy](PRIVACY.md)
- [Cloudflare / Patt diagnostic](docs/patt-diagnostic.md), an isolated Xray experiment
- [PattN reference A/B diagnostic](docs/patt-reference-ab.md), which compares the PattN Xray engine with official Xray
