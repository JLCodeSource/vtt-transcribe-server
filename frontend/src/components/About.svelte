<script lang="ts">
  import { onMount } from 'svelte';

  const REPO_URL = 'https://github.com/JLCodeSource/vtt-transcribe-server';

  let serverSha = $state('');
  let coreSha = $state('');

  /** A SHA from /health, or '' when it is unset ("unknown") or not a string. */
  const known = (sha: unknown): string => (typeof sha === 'string' && sha !== 'unknown' ? sha : '');

  onMount(async () => {
    try {
      const response = await fetch('/health');
      if (!response.ok) return;
      const body = (await response.json()) as {
        build?: { server_sha?: unknown; core_sha?: unknown };
      };
      serverSha = known(body.build?.server_sha);
      coreSha = known(body.build?.core_sha);
    } catch {
      // The build line is a nicety: without /health the page just omits it.
    }
  });
</script>

<div class="page-header">
  <h2>About VTT Transcribe</h2>
  <p>Learn more about this application</p>
</div>
<div class="content-card">
  <p>
    VTT Transcribe is an AI-powered video transcription tool that uses OpenAI's Whisper model for
    accurate speech-to-text conversion and sherpa-onnx for speaker diarization.
  </p>
  <h3>Features:</h3>
  <ul>
    <li>High-quality audio transcription</li>
    <li>Speaker diarization</li>
    <li>Multi-language support</li>
    <li>Automatic translation</li>
    <li>VTT subtitle export</li>
  </ul>
  {#if serverSha || coreSha}
    <p class="build">
      Build:
      {#if serverSha}
        server
        <a href={`${REPO_URL}/commit/${serverSha}`}><code>{serverSha.slice(0, 7)}</code></a>
      {/if}
      {#if coreSha}
        core <code>{coreSha.slice(0, 7)}</code>
      {/if}
    </p>
  {/if}
</div>

<style>
  .page-header {
    margin-bottom: var(--space-5);
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .page-header h2 {
    font-size: var(--text-2xl);
    letter-spacing: -0.015em;
  }

  .page-header p {
    color: var(--text-muted);
  }

  .content-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow-sm);
    padding: var(--space-5);
  }

  .content-card ul {
    line-height: 1.8;
    color: var(--text-muted);
  }

  .content-card h3 {
    margin: var(--space-5) 0 var(--space-2);
  }

  .build {
    color: var(--text-muted);
  }

  @media (max-width: 800px) {
    .content-card {
      padding: var(--space-4);
    }

    .page-header h2 {
      font-size: var(--text-xl);
    }
  }
</style>
