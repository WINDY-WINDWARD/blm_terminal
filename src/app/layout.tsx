import type { Metadata } from "next";
import { JetBrains_Mono } from "next/font/google";
import "./globals.css";
import "driver.js/dist/driver.css";
import "@/components/tutorial/tutorial.css";
import { Providers } from "@/components/Providers";
import { NotifAlertModal } from "@/components/NotifAlertModal";
import { LayoutToast } from "@/components/LayoutToast";
import { DataMaintenanceBanner } from "@/components/DataMaintenanceBanner";
import { UpdateModal } from "@/components/UpdateModal";
import { AdvancedScrapingModal } from "@/components/modals/AdvancedScrapingModal";
import { FirstLaunchModal } from "@/components/modals/FirstLaunchModal";
import { AiProvidersModalHost } from "@/components/modals/AiProvidersModalHost";
import { ExternalAiSetupModalHost } from "@/components/modals/ExternalAiSetupModalHost";
import { TourGuide } from "@/components/tutorial/TourGuide";

const jetBrainsMono = { variable: "font-mono" };

export const metadata: Metadata = {
  title: "BLM Terminal",
  description: "OpenAlgo Financial Terminal",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className={`${jetBrainsMono.variable} antialiased`}>
        <Providers>
          {children}
          <NotifAlertModal />
          <LayoutToast />
          <DataMaintenanceBanner />
          <UpdateModal />
          <AdvancedScrapingModal />
          <FirstLaunchModal />
          <AiProvidersModalHost />
          <ExternalAiSetupModalHost />
          <TourGuide />
        </Providers>
      </body>
    </html>
  );
}
