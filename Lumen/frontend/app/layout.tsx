import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";
import { Sidebar } from "@/components/sidebar";

const inter = Inter({
  subsets: ["latin"],
  weight: ["300", "400", "500", "600", "700", "800"],
  variable: "--font-inter",
});

export const metadata: Metadata = {
  title: "Job Hunter",
  description: "AI-powered job hunting dashboard",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body className={`${inter.className} bg-background text-text-primary antialiased`}>
        <Sidebar />
        {/*
          `pl-64` was unconditional, so at every width the content was inset by
          the full sidebar rail - on a narrow window that left almost nothing to
          render into and the page collapsed into overlapping text. The inset now
          applies only from `lg` up, where the rail is actually on screen.

          `min-w-0` matters as much as the padding: without it a wide child (a
          table, a long unbroken URL) sets the main element's minimum width and
          pushes the whole layout sideways instead of scrolling inside its own
          container.
        */}
        <main className="min-h-screen min-w-0 overflow-x-hidden lg:pl-64">
          <div className="mx-auto max-w-7xl p-4 pt-16 sm:p-6 sm:pt-16 lg:p-8">
            {children}
          </div>
        </main>
      </body>
    </html>
  );
}
