package relay

import (
	"context"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// NordVPN sign-in and fleet, for the phone.
//
// NordVPN is the one provider whose list carries the servers' own addresses,
// so its configs are written already pinned, straight into the folder the app
// reads - there is no inbox and no pin step after. Sign-in is a browser flow
// like the desktop's: the phone opens the page NordBeginJSON hands back, the
// person signs in on NordVPN's own page, and the window comes back with an
// exchange token that NordCompleteJSON turns into the service credential.

// NordServersJSON fetches NordVPN's fleet and makes the pinned folder's Nord
// exits exactly that list - writing what is new, taking away what Nord no
// longer lists. The addresses come with the list, so nothing is pinned after.
//
// perCity is how many of each city's servers to keep: any number, or 0 for all.
func NordServersJSON(timeoutMs, perCity int) (out string) {
	defer said(&out)

	ctx, cancel := context.WithTimeout(context.Background(), ms(timeoutMs))
	defer cancel()

	folder, total, countries, written, removed, kept, err := core.WriteNordConfigs(
		ctx, core.PinnedDir(), ms(timeoutMs), perCity)
	if err != nil {
		return apiRefusal(err)
	}
	return encode(struct {
		OK        bool   `json:"ok"`
		Folder    string `json:"folder"`
		Total     int    `json:"total"`
		Countries int    `json:"countries"`
		Written   int    `json:"written"`
		Removed   int    `json:"removed"`
		Kept      int    `json:"kept"`
	}{true, folder, total, countries, written, removed, kept})
}

// NordBeginJSON starts a sign-in: the url to open in the window, and the
// attempt + verifier the phone must hand back to NordCompleteJSON. The pair
// belongs to this one sign-in; the phone keeps it only until the window closes.
func NordBeginJSON(timeoutMs int) (out string) {
	defer said(&out)

	ctx, cancel := context.WithTimeout(context.Background(), ms(timeoutMs))
	defer cancel()

	login, err := core.NordBeginLogin(ctx, ms(timeoutMs))
	if err != nil {
		return apiRefusal(err)
	}
	return encode(struct {
		OK       bool   `json:"ok"`
		URL      string `json:"url"`
		Attempt  string `json:"attempt"`
		Verifier string `json:"verifier"`
	}{true, login.URL, login.Attempt, login.Verifier})
}

// NordExchangeFrom is the exchange token out of whatever the sign-in window
// ended on - its address, the Continue button's nordvpn:// link, or the token
// alone. Empty when there is none, so the phone knows the window is not done.
func NordExchangeFrom(text string) string { return core.NordExchangeFrom(text) }

// NordCompleteJSON finishes the sign-in the attempt + verifier began: the
// exchange token becomes the service credential the proxy takes, plus the name
// to file the account under. These go to the keystore and the credential file,
// and nowhere near the page.
func NordCompleteJSON(attempt, verifier, exchangeToken string, timeoutMs int) (out string) {
	defer said(&out)

	ctx, cancel := context.WithTimeout(context.Background(), ms(timeoutMs))
	defer cancel()

	cred, err := core.NordComplete(ctx,
		core.NordLogin{Attempt: attempt, Verifier: verifier}, exchangeToken, ms(timeoutMs))
	if err != nil {
		return apiRefusal(err)
	}
	return encode(struct {
		OK       bool   `json:"ok"`
		User     string `json:"user"`
		Password string `json:"password"`
		Email    string `json:"email"`
		Username string `json:"username"`
	}{true, cred.User, cred.Password, cred.Email, cred.Username})
}
