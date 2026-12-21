import { Link, NavLink, useNavigate } from "react-router";
import { CircleUserRound, Search } from "lucide-react";

import { useAuth } from "@/hooks/use-auth.js";
import { NAV_GROUPS } from "@/components/navigation/nav-config.js";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter as ShadcnSidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader as ShadcnSidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  SidebarSeparator,
} from "@/components/ui/sidebar.jsx";
import { useSidebar } from "@/hooks/use-sidebar.js";
import { cn } from "@/lib/utils.js";

/**
 * UniSchedule official shadcn Sidebar integration.
 * Light-mode editorial sidebar (#F8FAFC) matching the login surface.
 */
export function AppSidebar({ onOpenSearch }) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const { setOpenMobile } = useSidebar();

  const handleLogout = async () => {
    setOpenMobile(false);
    await logout();
    navigate("/login", { replace: true });
  };

  return (
    <Sidebar collapsible="icon" className="border-r border-slate-200 bg-[#F8FAFC] text-slate-700">
      {/* Header: Clean UniSchedule wordmark and Search quick-button */}
      <ShadcnSidebarHeader className="p-3 group-data-[collapsible=icon]:p-2 group-data-[collapsible=icon]:flex group-data-[collapsible=icon]:flex-col group-data-[collapsible=icon]:items-center">
        <SidebarMenu className="group-data-[collapsible=icon]:items-center group-data-[collapsible=icon]:justify-center">
          <SidebarMenuItem className="group-data-[collapsible=icon]:flex group-data-[collapsible=icon]:justify-center">
            <SidebarMenuButton
              size="lg"
              asChild
              tooltip="UniSchedule Home"
              className="hover:bg-slate-100 active:bg-slate-200/70 group-data-[collapsible=icon]:size-8! group-data-[collapsible=icon]:p-0! group-data-[collapsible=icon]:justify-center"
            >
              <Link
                to="/"
                onClick={() => setOpenMobile(false)}
                className="flex items-center px-1 no-underline outline-none focus-visible:ring-2 focus-visible:ring-[#0F172A]/20 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:px-0"
              >
                <span className="hidden font-display text-lg font-bold text-[#0F172A] group-data-[collapsible=icon]:inline">
                  U
                </span>
                <div className="flex flex-col truncate leading-none group-data-[collapsible=icon]:hidden">
                  <span className="font-display text-lg font-bold tracking-tight text-[#0F172A]">
                    UniSchedule
                  </span>
                  <span className="mt-1 text-[11px] text-slate-500">University scheduling</span>
                </div>
              </Link>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>

        {/* Search quick button */}
        {onOpenSearch ? (
          <>
            <div className="mt-1 group-data-[collapsible=icon]:hidden">
              <button
                type="button"
                onClick={() => {
                  setOpenMobile(false);
                  onOpenSearch();
                }}
                className="flex w-full items-center justify-between rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-500 transition-colors hover:border-slate-300 hover:text-slate-900 focus-visible:ring-2 focus-visible:ring-[#0F172A]/20"
                aria-label="Open universal search (Ctrl+K)"
              >
                <span className="flex items-center gap-2">
                  <Search className="size-3.5 text-slate-400" aria-hidden="true" />
                  <span className="truncate">Search UniSchedule...</span>
                </span>
                <kbd className="rounded border border-slate-200 bg-slate-50 px-1 py-0.5 text-[10px] text-slate-500">
                  ⌘K
                </kbd>
              </button>
            </div>

            {/* Collapsed Search Icon Trigger Button */}
            <SidebarMenu className="hidden group-data-[collapsible=icon]:flex group-data-[collapsible=icon]:items-center group-data-[collapsible=icon]:justify-center">
              <SidebarMenuItem className="group-data-[collapsible=icon]:flex group-data-[collapsible=icon]:justify-center">
                <SidebarMenuButton
                  onClick={() => onOpenSearch()}
                  tooltip="Search (Ctrl+K)"
                  aria-label="Open universal search (Ctrl+K)"
                  className="justify-center text-slate-600 hover:bg-slate-100 hover:text-slate-900 group-data-[collapsible=icon]:size-8! group-data-[collapsible=icon]:p-0! group-data-[collapsible=icon]:justify-center"
                >
                  <Search className="size-4 text-slate-500" aria-hidden="true" />
                  <span className="sr-only">Search</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
            </SidebarMenu>
          </>
        ) : null}
      </ShadcnSidebarHeader>

      {/* Main Nav Content grouped by section */}
      <SidebarContent className="px-2 pt-1 pb-2 group-data-[collapsible=icon]:px-0 group-data-[collapsible=icon]:py-2">
        {NAV_GROUPS.map((group) => {
          const role = user?.role || "admin";
          const isAdmin = role === "admin";
          const canEdit = isAdmin || role === "coordinator";
          const visibleItems = group.items.filter(
            (item) => (!item.adminOnly || isAdmin) && (!item.editorOnly || canEdit)
          );
          if (visibleItems.length === 0) return null;
          return (
            <SidebarGroup key={group.label} className="py-1 group-data-[collapsible=icon]:px-0 group-data-[collapsible=icon]:py-1">
              <SidebarGroupLabel className="px-2 text-[0.68rem] font-semibold tracking-[0.08em] text-slate-400 uppercase group-data-[collapsible=icon]:hidden">
                {group.label}
              </SidebarGroupLabel>
              <SidebarGroupContent className="group-data-[collapsible=icon]:w-full">
                <SidebarMenu className="group-data-[collapsible=icon]:items-center group-data-[collapsible=icon]:justify-center">
                  {visibleItems.map((item) => {
                    const Icon = item.icon;

                    if (item.action === "logout") {
                      return (
                        <SidebarMenuItem key={item.label} className="group-data-[collapsible=icon]:flex group-data-[collapsible=icon]:justify-center">
                          <SidebarMenuButton
                            onClick={handleLogout}
                            tooltip={item.label}
                            className="text-slate-600 hover:bg-slate-100 hover:text-[#0F172A] focus-visible:ring-2 focus-visible:ring-[#0F172A]/20 group-data-[collapsible=icon]:justify-center"
                          >
                            <Icon className="size-4 shrink-0 opacity-80" aria-hidden="true" />
                            <span>{item.label}</span>
                          </SidebarMenuButton>
                        </SidebarMenuItem>
                      );
                    }

                    return (
                      <SidebarMenuItem key={item.to} className="group-data-[collapsible=icon]:flex group-data-[collapsible=icon]:justify-center">
                        <NavLink
                          to={item.to}
                          end={item.end}
                          onClick={() => setOpenMobile(false)}
                          className={({ isActive }) =>
                            cn(
                              "w-full block no-underline group-data-[collapsible=icon]:flex group-data-[collapsible=icon]:justify-center",
                              isActive ? "pointer-events-auto" : ""
                            )
                          }
                        >
                          {({ isActive }) => (
                            <SidebarMenuButton
                              isActive={isActive}
                              tooltip={item.label}
                              className={cn(
                                "w-full text-slate-600 hover:bg-slate-100 hover:text-[#0F172A] focus-visible:ring-2 focus-visible:ring-[#0F172A]/20 group-data-[collapsible=icon]:justify-center",
                                isActive &&
                                  "bg-slate-200/75 font-medium text-[#0F172A] hover:bg-slate-200/85 hover:text-[#0F172A]"
                              )}
                            >
                              <Icon
                                className={cn(
                                  "size-4 shrink-0 opacity-75",
                                  isActive && "opacity-100 text-[#0F172A]"
                                )}
                                aria-hidden="true"
                              />
                              <span className="truncate group-data-[collapsible=icon]:hidden">{item.label}</span>
                            </SidebarMenuButton>
                          )}
                        </NavLink>
                      </SidebarMenuItem>
                    );
                  })}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          );
        })}
      </SidebarContent>

      <SidebarSeparator className="bg-slate-200" />

      {/* Footer: User profile / Account summary anchored at bottom */}
      <ShadcnSidebarFooter className="p-2 group-data-[collapsible=icon]:p-2 group-data-[collapsible=icon]:flex group-data-[collapsible=icon]:flex-col group-data-[collapsible=icon]:items-center">
        {user ? (
          <SidebarMenu className="group-data-[collapsible=icon]:items-center group-data-[collapsible=icon]:justify-center">
            <SidebarMenuItem className="group-data-[collapsible=icon]:flex group-data-[collapsible=icon]:justify-center">
              <SidebarMenuButton
                size="lg"
                tooltip={`Signed in as ${user.username}`}
                className="hover:bg-slate-100 cursor-default group-data-[collapsible=icon]:size-8! group-data-[collapsible=icon]:p-0! group-data-[collapsible=icon]:justify-center"
              >
                <div className="flex size-8 shrink-0 items-center justify-center rounded-full border border-slate-200 bg-white text-slate-500">
                  <CircleUserRound className="size-4 text-slate-500" aria-hidden="true" />
                </div>
                <div className="flex flex-col truncate leading-tight group-data-[collapsible=icon]:hidden">
                  <span className="text-[11px] text-slate-500">Signed in as</span>
                  <span className="truncate text-xs font-medium text-[#0F172A]">{user.username}</span>
                </div>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        ) : null}
      </ShadcnSidebarFooter>

      {/* Interactive desktop drag/toggle rail */}
      <SidebarRail />
    </Sidebar>
  );
}

/**
 * Backward-compatible SidebarBody export for any existing consumer or test.
 */
export function SidebarBody({ onNavigate, onOpenSearch }) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();

  const handleLogout = async () => {
    onNavigate?.();
    await logout();
    navigate("/login", { replace: true });
  };

  return (
    <div className="flex h-full flex-col overflow-y-auto no-scrollbar p-4 bg-[#F8FAFC] text-slate-700 border-r border-slate-200">
      {/* Brand */}
      <div className="mb-4">
        <Link
          to="/"
          onClick={onNavigate}
          className="font-display text-xl font-bold tracking-tight text-[#0F172A] no-underline outline-none focus-visible:ring-2 focus-visible:ring-[#0F172A]/20"
        >
          UniSchedule
        </Link>
        <span className="mt-0.5 block text-xs text-slate-500">University scheduling</span>

        {onOpenSearch ? (
          <button
            type="button"
            onClick={() => {
              onNavigate?.();
              onOpenSearch();
            }}
            className="mt-3 flex w-full items-center justify-between rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-500 transition-colors hover:border-slate-300 hover:text-slate-900 focus-visible:ring-2 focus-visible:ring-[#0F172A]/20"
            aria-label="Open universal search (Ctrl+K)"
          >
            <span className="flex items-center gap-2">
              <Search className="size-3.5 text-slate-400" aria-hidden="true" />
              <span>Search UniSchedule...</span>
            </span>
            <kbd className="rounded border border-slate-200 bg-slate-50 px-1 py-0.5 text-[10px] text-slate-500">
              ⌘K
            </kbd>
          </button>
        ) : null}
      </div>

      {/* Nav list */}
      <nav aria-label="Primary" className="flex flex-1 flex-col gap-4">
        {NAV_GROUPS.map((group) => (
          <div key={group.label}>
            <p className="mb-1.5 px-2.5 text-[0.68rem] font-medium tracking-[0.07em] text-slate-400 uppercase">
              {group.label}
            </p>
            <ul className="flex flex-col gap-0.5">
              {group.items.map((item) => {
                const Icon = item.icon;
                const linkClass = ({ isActive }) =>
                  cn(
                    "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-[0.87rem] text-slate-600 no-underline transition-colors outline-none hover:bg-slate-100 hover:text-[#0F172A] focus-visible:ring-2 focus-visible:ring-[#0F172A]/20",
                    isActive && "bg-slate-200/75 font-medium text-[#0F172A] hover:bg-slate-200/85 hover:text-[#0F172A]"
                  );
                if (item.action === "logout") {
                  return (
                    <li key={item.label}>
                      <button
                        type="button"
                        onClick={handleLogout}
                        className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-[0.87rem] text-slate-600 transition-colors outline-none hover:bg-slate-100 hover:text-[#0F172A] focus-visible:ring-2 focus-visible:ring-[#0F172A]/20"
                      >
                        <Icon className="size-4 w-[1.1rem] shrink-0 text-center opacity-80" aria-hidden="true" />
                        {item.label}
                      </button>
                    </li>
                  );
                }
                return (
                  <li key={item.to}>
                    <NavLink to={item.to} end={item.end} onClick={onNavigate} className={linkClass}>
                      <Icon className="size-4 w-[1.1rem] shrink-0 text-center opacity-80" aria-hidden="true" />
                      {item.label}
                    </NavLink>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </nav>

      {/* Footer */}
      {user ? (
        <div className="mt-6 flex items-center gap-2 border-t border-slate-200 px-2.5 pt-4 text-xs text-slate-500">
          <CircleUserRound className="size-4 shrink-0" aria-hidden="true" />
          <span className="truncate">
            Signed in as <span className="font-medium text-[#0F172A]">{user.username}</span>
          </span>
        </div>
      ) : null}
    </div>
  );
}
