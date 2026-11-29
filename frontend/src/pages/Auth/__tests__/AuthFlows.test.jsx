// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PasswordInput } from "@/components/auth/PasswordInput.jsx";
import { LoginPage } from "@/pages/Login/LoginPage.jsx";
import { SignUpPage } from "@/pages/Auth/SignUpPage.jsx";
import { AuthProvider, RequireAuth } from "@/app/auth.jsx";
import { ApiError } from "@/services/api/client.js";
import * as authApi from "@/services/api/auth.js";
import * as authHook from "@/hooks/use-auth.js";
import * as supabaseLib from "@/lib/supabase.js";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let root = null;
let container = null;

function mount(element) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root.render(element);
  });
  return container;
}

async function flush() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

function setInputValue(input, value) {
  const setter = Object.getOwnPropertyDescriptor(
    window.HTMLInputElement.prototype,
    "value"
  ).set;
  setter.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

afterEach(() => {
  if (root) {
    act(() => root.unmount());
    root = null;
  }
  if (container) {
    container.remove();
    container = null;
  }
  vi.restoreAllMocks();
});

describe("PasswordInput", () => {
  it("toggles password visibility between hidden and shown", () => {
    const el = mount(<PasswordInput id="pwd" aria-label="Password" />);
    const input = el.querySelector("input");
    const toggle = el.querySelector("button");

    expect(input.type).toBe("password");
    expect(toggle.textContent).toBe("show");
    expect(toggle.getAttribute("aria-label")).toBe("Show password");

    act(() => {
      toggle.click();
    });
    expect(input.type).toBe("text");
    expect(toggle.textContent).toBe("hide");
    expect(toggle.getAttribute("aria-label")).toBe("Hide password");

    act(() => {
      toggle.click();
    });
    expect(input.type).toBe("password");
  });
});

describe("LoginPage", () => {
  it("renders light-mode split auth links without passkey, GitHub, or SSO buttons", () => {
    vi.spyOn(authHook, "useAuth").mockReturnValue({
      status: "out",
      user: null,
      authError: "",
      refresh: vi.fn(),
    });

    const el = mount(
      <MemoryRouter initialEntries={["/login"]}>
        <LoginPage />
      </MemoryRouter>
    );

    const heading = el.querySelector("h1");
    expect(heading?.textContent).toBe("Sign in");
    const links = Array.from(el.querySelectorAll("a"));
    expect(links.some((a) => a.getAttribute("href") === "/signup")).toBe(true);
    expect(links.some((a) => a.getAttribute("href") === "/forgot-password")).toBe(true);
    expect(el.textContent).not.toMatch(/passkey/i);
    expect(el.textContent).not.toMatch(/github/i);
    expect(el.textContent).not.toMatch(/single sign-on/i);
  });
});

describe("SignUpPage", () => {
  it("validates password confirmation mismatch and links back to /login", async () => {
    vi.spyOn(authHook, "useAuth").mockReturnValue({
      status: "out",
      user: null,
      refresh: vi.fn(),
    });

    const el = mount(
      <MemoryRouter initialEntries={["/signup"]}>
        <SignUpPage />
      </MemoryRouter>
    );

    const links = Array.from(el.querySelectorAll("a"));
    expect(links.some((a) => a.getAttribute("href") === "/login")).toBe(true);
    expect(el.textContent).not.toMatch(/administrator.*approve/i);

    const [nameInput, emailInput, pwdInput, confirmInput] = Array.from(
      el.querySelectorAll("input")
    );
    const form = el.querySelector("form");

    await act(async () => {
      setInputValue(nameInput, "Ada Lovelace");
      setInputValue(emailInput, "ada@uni.edu");
      setInputValue(pwdInput, "Secret1234");
      setInputValue(confirmInput, "Different1234");
    });

    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await flush();

    expect(el.textContent).toContain("Passwords do not match.");
  });

  it("redirects directly to / on signup when Supabase returns an active session", async () => {
    const refreshMock = vi.fn().mockResolvedValue("in");
    vi.spyOn(authHook, "useAuth").mockReturnValue({
      status: "out",
      user: null,
      refresh: refreshMock,
    });
    const signUpSpy = vi.fn().mockResolvedValue({
      data: { session: { access_token: "tok" }, user: { id: "u1" } },
      error: null,
    });
    vi.spyOn(supabaseLib.supabase.auth, "signUp").mockImplementation(signUpSpy);

    const el = mount(
      <MemoryRouter initialEntries={["/signup"]}>
        <Routes>
          <Route path="/signup" element={<SignUpPage />} />
          <Route path="/" element={<div>Dashboard Screen</div>} />
          <Route path="/pending-approval" element={<div>Pending Screen</div>} />
        </Routes>
      </MemoryRouter>
    );

    const [nameInput, emailInput, pwdInput, confirmInput] = Array.from(
      el.querySelectorAll("input")
    );
    const form = el.querySelector("form");

    await act(async () => {
      setInputValue(nameInput, "Ada Lovelace");
      setInputValue(emailInput, "ada@uni.edu");
      setInputValue(pwdInput, "Secret1234");
      setInputValue(confirmInput, "Secret1234");
    });

    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await flush();

    expect(signUpSpy).toHaveBeenCalledTimes(1);
    expect(refreshMock).toHaveBeenCalledTimes(1);
    expect(el.textContent).toContain("Dashboard Screen");
    expect(el.textContent).not.toContain("Pending Screen");
  });
});

describe("AuthProvider deactivated account handling", () => {
  it("redirects to /login and surfaces deactivated message on 403 ACCOUNT_DEACTIVATED", async () => {
    vi.spyOn(supabaseLib, "isSupabaseConfigured").mockReturnValue(false);
    vi.spyOn(authApi, "me").mockRejectedValue(
      new ApiError("This account has been deactivated. Contact an administrator.", {
        status: 403,
        payload: { code: "ACCOUNT_DEACTIVATED" },
      })
    );

    const el = mount(
      <MemoryRouter initialEntries={["/"]}>
        <AuthProvider>
          <Routes>
            <Route
              path="/"
              element={
                <RequireAuth>
                  <div>Protected App</div>
                </RequireAuth>
              }
            />
            <Route path="/login" element={<LoginPage />} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>
    );

    await flush();
    await flush();

    expect(el.textContent).toContain(
      "This account has been deactivated. Contact an administrator."
    );
    expect(el.textContent).not.toContain("Protected App");
  });
});
