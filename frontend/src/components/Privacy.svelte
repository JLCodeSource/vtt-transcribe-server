<script lang="ts">
  interface Props {
    onclose?: () => void;
  }

  const { onclose }: Props = $props();
</script>

<article class="privacy">
  {#if onclose}
    <button type="button" class="back" onclick={onclose}>← Back</button>
  {/if}
  <h2>Privacy notice</h2>
  <p>
    This service transcribes recordings for you. This is what it keeps, for how long, who else sees
    it and how to remove it.
  </p>

  <h3>What is stored</h3>
  <ul>
    <li>
      Your account: username, email address and a hashed password (never the password itself).
    </li>
    <li>Your uploaded audio and video files, while a job is kept.</li>
    <li>
      The transcripts made from them, and every version of the output: the original text, each
      translation and each speaker (diarization) run.
    </li>
    <li>Job history: file names, status and timestamps.</li>
    <li>If you save one, your OpenAI key, stored encrypted.</li>
  </ul>

  <h3>How long it is kept</h3>
  <p>You choose per upload, as a default in your profile, or later on the job:</p>
  <ul>
    <li>
      By default, for 7 days after a job finishes (the operator of this server can change this
      default).
    </li>
    <li>
      "Delete after download": removed 15 minutes after you first download it, or 24 hours after it
      finishes if you never do.
    </li>
    <li>"Keep": kept until you delete it.</li>
  </ul>
  <p>
    Expired jobs are removed automatically with their audio and all their versions. Backups of the
    server expire on a schedule too, so a deleted item can remain in a backup until that backup ages
    out.
  </p>

  <h3>Who sees your audio</h3>
  <p>
    Audio is sent to OpenAI only when you choose the OpenAI engine, using OpenAI's terms. The local
    engine and speaker detection run on this server and send nothing elsewhere.
  </p>

  <h3>How to delete</h3>
  <ul>
    <li>One job: press Delete on the Jobs page. Its audio and all its versions go with it.</li>
    <li>
      Everything: Profile &amp; settings → "Delete my account…" removes your account, jobs, stored
      audio, results and saved key.
    </li>
  </ul>
</article>

<style>
  .privacy {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    max-width: 44rem;
  }

  .back {
    align-self: flex-start;
  }

  ul {
    line-height: 1.7;
    padding-left: var(--space-5);
  }
</style>
