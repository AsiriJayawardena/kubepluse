import { Checkbox, PasswordInput } from '@carbon/react';
import { useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';

import { closeSignIn, signIn, useAuth } from '../../api/auth';
import { Notice } from '../feedback';
import { Dialog } from './Dialog';

/**
 * Asks for the dashboard token (auth mode `token`). The token goes to memory and, unless "Keep me
 * signed in on this browser" is unticked, localStorage (api/auth.ts; docs/specs/ui-design.md,
 * "Sign-in"); it is never echoed or logged.
 * Opens from the header or when core answers 401, and refetches everything after a sign-in.
 */
export function SignInModal() {
  const { promptOpen, reason } = useAuth();
  const queryClient = useQueryClient();
  const [value, setValue] = useState('');
  const [remember, setRemember] = useState(true);
  const [refused, setRefused] = useState(false);

  // Every opening starts afresh, and a token that was typed is dropped as soon as the dialog closes.
  // The reason is cleared then too; what the dialog shows stays as it is on its way out.
  const [open, setOpen] = useState(promptOpen);
  if (open !== promptOpen) {
    setOpen(promptOpen);
    setValue('');
    if (promptOpen) {
      setRemember(true);
      setRefused(false);
    }
  }
  if (reason === 'unauthorized' && !refused) setRefused(true);

  function submit() {
    if (!signIn(value, { remember })) return;
    setValue('');
    void queryClient.invalidateQueries();
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    submit();
  }

  return (
    <Dialog
      open={promptOpen}
      size="sm"
      modalHeading="Sign in with a dashboard token"
      primaryButtonText="Sign in"
      secondaryButtonText="Cancel"
      primaryButtonDisabled={value.trim() === ''}
      onRequestSubmit={submit}
      onRequestClose={closeSignIn}
      selectorPrimaryFocus="#kp-token-input"
    >
      <form onSubmit={onSubmit} className="kp-signin">
        {refused ? (
          <Notice
            kind="warning"
            title="Sign in required"
            body="Core refused the request: the token is missing, wrong or expired. Paste a valid token to continue."
            onLayer
          />
        ) : null}
        <p className="kp-prose">
          Paste the dashboard token that was set when KubePulse was installed. It is sent to core as a bearer token.
        </p>
        <PasswordInput
          id="kp-token-input"
          labelText="Dashboard token"
          autoComplete="off"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          showPasswordLabel="Show token"
          hidePasswordLabel="Hide token"
        />
        <Checkbox
          id="kp-token-remember"
          labelText="Keep me signed in on this browser"
          helperText="Stores the token in this browser so a refresh or restart doesn't ask again. Untick on a shared computer."
          checked={remember}
          onChange={(_, { checked }) => setRemember(checked)}
        />
        {/* Lets Enter submit; the modal's own button does the same. */}
        <button type="submit" hidden tabIndex={-1} />
      </form>
    </Dialog>
  );
}
