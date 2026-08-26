import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";
import { QueryProvider } from "@/components/providers/query-provider";

const inter = Inter({
  variable: "--font-inter",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: "CryptoTrader Pro | Automated Crypto Trading Platform",
  description:
    "Production-ready automated crypto trading platform. Receive TradingView signals, manage risk, and execute orders on Binance.",
  keywords: [
    "crypto",
    "trading",
    "bot",
    "binance",
    "tradingview",
    "automation",
  ],
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${inter.variable} h-full antialiased dark`}>
      <body className="min-h-full flex flex-col bg-gray-950 text-gray-100 font-sans">
        <QueryProvider>{children}</QueryProvider>
      </body>
    </html>
  );
}
