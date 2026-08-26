"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Bot,
  LayoutDashboard,
  Layers,
  ArrowLeftRight,
  TrendingUp,
  Settings,
  LogOut,
  ShieldCheck,
  Zap,
} from "lucide-react";
import { useAuthStore } from "@/stores/auth-store";
import { cn } from "@/lib/utils";

const NAV_ITEMS = [
  { label: "Dashboard", href: "/dashboard", icon: LayoutDashboard },
  { label: "Strategies", href: "/strategies", icon: Layers },
  { label: "Positions", href: "/positions", icon: TrendingUp },
  { label: "Orders", href: "/orders", icon: ArrowLeftRight },
  { label: "API Credentials", href: "/settings", icon: Settings },
];

export function DashboardLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, logout } = useAuthStore();

  const handleLogout = () => {
    logout();
    router.push("/login");
  };

  return (
    <div className="min-h-screen bg-gray-950 text-gray-100 flex">
      {/* Sidebar */}
      <aside className="w-64 border-r border-gray-800/80 bg-gray-950/80 backdrop-blur-md flex flex-col shrink-0">
        <div className="h-16 border-b border-gray-800/80 px-6 flex items-center gap-3">
          <div className="w-8 h-8 rounded-lg bg-gradient-to-tr from-emerald-500 to-teal-400 flex items-center justify-center shadow-md shadow-emerald-500/20">
            <Bot className="w-5 h-5 text-gray-950" />
          </div>
          <span className="font-bold text-lg tracking-tight bg-clip-text text-transparent bg-gradient-to-r from-white to-gray-400">
            CryptoTrader<span className="text-emerald-400">.Pro</span>
          </span>
        </div>

        {/* Navigation Items */}
        <nav className="flex-1 px-4 py-6 space-y-1.5">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = pathname === item.href;
            return (
              <Link
                key={item.href}
                href={item.href}
                className={cn(
                  "flex items-center gap-3 px-3.5 py-2.5 rounded-xl text-sm font-medium transition-all",
                  isActive
                    ? "bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 font-semibold"
                    : "text-gray-400 hover:text-gray-200 hover:bg-gray-900/60"
                )}
              >
                <Icon className={cn("w-4 h-4", isActive ? "text-emerald-400" : "text-gray-400")} />
                {item.label}
              </Link>
            );
          })}
        </nav>

        {/* Bottom User Profile */}
        <div className="p-4 border-t border-gray-800/80">
          <div className="flex items-center justify-between p-2 rounded-xl bg-gray-900/40 border border-gray-800/50">
            <div className="flex items-center gap-2.5 overflow-hidden">
              <div className="w-8 h-8 rounded-lg bg-gray-800 flex items-center justify-center font-bold text-xs text-emerald-400 shrink-0">
                {user?.username ? user.username.slice(0, 2).toUpperCase() : "TR"}
              </div>
              <div className="truncate">
                <p className="text-xs font-semibold text-gray-200 truncate">
                  {user?.username || "Trader User"}
                </p>
                <p className="text-[10px] text-gray-500 truncate">
                  {user?.email || "trader@cryptotrader.pro"}
                </p>
              </div>
            </div>
            <button
              onClick={handleLogout}
              title="Sign Out"
              className="p-1.5 rounded-lg text-gray-400 hover:text-rose-400 hover:bg-rose-500/10 transition-colors"
            >
              <LogOut className="w-4 h-4" />
            </button>
          </div>
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex-1 flex flex-col min-w-0">
        <header className="h-16 border-b border-gray-800/80 px-8 flex items-center justify-between bg-gray-950/40 backdrop-blur-sm">
          <div className="flex items-center gap-3">
            <div className="flex items-center gap-2 px-3 py-1 rounded-full bg-emerald-500/10 border border-emerald-500/20 text-emerald-400 text-xs font-semibold">
              <span className="w-2 h-2 rounded-full bg-emerald-400 animate-pulse" />
              Engine Online
            </div>
          </div>

          <div className="flex items-center gap-3">
            <div className="text-xs text-gray-400 bg-gray-900/80 px-3 py-1.5 rounded-lg border border-gray-800">
              Binance Testnet: <span className="text-emerald-400 font-semibold">Active</span>
            </div>
          </div>
        </header>

        <main className="flex-1 p-8 overflow-y-auto">{children}</main>
      </div>
    </div>
  );
}
