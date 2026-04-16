import type { Metadata } from "next";
import { Geist_Mono } from "next/font/google";
import "./globals.css";

const mono = Geist_Mono({ variable: "--font-geist-mono", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "Polymarket BTC Bot",
  description: "BTC 5m Up/Down Prediction Dashboard",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${mono.variable} h-full`}>
      <body className="min-h-full bg-zinc-950 text-zinc-100 font-mono antialiased" suppressHydrationWarning>
        {children}
      </body>
    </html>
  );
}
