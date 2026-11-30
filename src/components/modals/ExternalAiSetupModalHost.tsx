'use client';

import { useAtom } from 'jotai';
import { ExternalAiSetupModal } from '@/components/modals/ExternalAiSetupModal';
import { showExternalAiSetupAtom } from '@/store/terminalStore';

export function ExternalAiSetupModalHost() {
  const [isOpen, setIsOpen] = useAtom(showExternalAiSetupAtom);

  return <ExternalAiSetupModal isOpen={isOpen} onClose={() => setIsOpen(false)} />;
}
