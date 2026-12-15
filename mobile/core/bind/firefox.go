package relay

import (
	"context"
	"time"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// Firefox VPN sign-in, pass and fleet, for the phone. See core/firefox.go for
// what each step is and why there is no password box.

// FirefoxServersJSON fetches Mozilla's server list and makes the pinned
// folder's Firefox exits exactly that list, each written already pinned: the
// names are Fastly's own and carry one address each, so there is no pin step.
func FirefoxServersJSON(timeoutMs int) (out string) {
	defer said(&out)

	ctx, cancel := context.WithTimeout(context.Background(), 3*ms(timeoutMs))
	defer cancel()

	folder, total, countries, written, removed, unresolved, err := core.WriteFirefoxConfigs(
		ctx, core.PinnedDir(), ms(timeoutMs), nil)
	if err != nil {
		return apiRefusal(err)
	}
	return encode(struct {
		OK         bool   `json:"ok"`
		Folder     string `json:"folder"`
		Total      int    `json:"total"`
		Countries  int    `json:"countries"`
		Written    int    `json:"written"`
		Removed    int    `json:"removed"`
		Unresolved int    `json:"unresolved"`
	}{true, folder, total, countries, written, removed, unresolved})
}

// FirefoxSessionFromJSON reads the account out of what the sign-in page keeps
// in its localStorage. ok is false until there is one.
func FirefoxSessionFromJSON(value string) (out string) {
	defer said(&out)

	got, ok := core.FirefoxSessionFrom(value)
	if !ok {
		return encode(struct {
			OK bool `json:"ok"`
		}{false})
	}
	return encode(struct {
		OK       bool   `json:"ok"`
		Session  string `json:"session"`
		Email    string `json:"email"`
		UID      string `json:"uid"`
		Verified bool   `json:"verified"`
	}{true, got.Session, got.Email, got.UID, got.Verified})
}

// FirefoxCompleteJSON turns the session token the window found into the
// refresh token that is kept, and spends the session.
func FirefoxCompleteJSON(session string, timeoutMs int) (out string) {
	defer said(&out)

	ctx, cancel := context.WithTimeout(context.Background(), 3*ms(timeoutMs))
	defer cancel()

	t, err := core.FirefoxComplete(ctx, session, ms(timeoutMs))
	if err != nil {
		return fxRefusal(err)
	}
	return fxTokens(t, "")
}

// FirefoxPassJSON buys a pass with what the account holds: a new access token
// first when the last one is about to lapse (or was refused), then the pass.
// What comes back is the account's tokens as they now stand, to be kept, and
// the pass with the time it ends. SetFirefoxPass hands it to the exits.
func FirefoxPassJSON(refresh, access string, accessExp int64, timeoutMs int) (out string) {
	defer said(&out)

	ctx, cancel := context.WithTimeout(context.Background(), 3*ms(timeoutMs))
	defer cancel()

	tokens := core.FxTokens{Refresh: refresh, Access: access, AccessExp: accessExp}
	renew := func() error {
		t, err := core.FirefoxRefreshAccess(ctx, tokens.Refresh, ms(timeoutMs))
		if err != nil {
			return err
		}
		tokens = t
		return nil
	}
	if access == "" || time.Unix(accessExp, 0).Sub(time.Now()) < core.FirefoxAccessMargin {
		if err := renew(); err != nil {
			return fxRefusal(err)
		}
	}
	pass, err := core.FirefoxFetchPass(ctx, tokens.Access, ms(timeoutMs))
	if err != nil {
		if fe, ok := err.(*core.FxError); ok && fe.Status == 401 {
			if err := renew(); err != nil {
				return fxRefusal(err)
			}
			pass, err = core.FirefoxFetchPass(ctx, tokens.Access, ms(timeoutMs))
		}
		if err != nil {
			return fxRefusal(err)
		}
	}
	return fxTokens(tokens, pass.Token, pass.Exp)
}

// SetFirefoxPass is the pass in use now. Every Firefox exit, including the
// one a tunnel is already carrying through, reads it for its next CONNECT.
func SetFirefoxPass(pass string) { core.SetFirefoxPass(pass) }

// FirefoxPassMarginSeconds is how long before a pass ends it should be
// renewed.
func FirefoxPassMarginSeconds() int { return int(core.FirefoxPassMargin / time.Second) }

func fxRefusal(err error) string {
	if fe, ok := err.(*core.FxError); ok {
		return encode(struct {
			OK    bool   `json:"ok"`
			Error string `json:"error"`
			Code  int    `json:"code"`
		}{false, fe.Message, fe.Status})
	}
	return apiRefusal(err)
}

func fxTokens(t core.FxTokens, pass string, exp ...int64) string {
	var end int64
	if len(exp) > 0 {
		end = exp[0]
	}
	return encode(struct {
		OK        bool   `json:"ok"`
		Refresh   string `json:"refresh"`
		Access    string `json:"access"`
		AccessExp int64  `json:"accessExp"`
		Pass      string `json:"pass"`
		Exp       int64  `json:"exp"`
	}{true, t.Refresh, t.Access, t.AccessExp, pass, end})
}
