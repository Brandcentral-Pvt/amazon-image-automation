import { Link } from "react-router-dom";
import { Heading, Panel } from "../components/Common";

export function HelpPage() {
  return (
    <>
      <Heading
        eyebrow="OPERATOR GUIDE"
        title="Run, inspect, improve"
        description="A practical guide to this local Gemini image workflow."
      />
      <div className="help-grid">
        <Panel title="Start a product">
          <ol className="prose-list">
            <li>
              Open <Link to="/asins">ASINs</Link>, paste a product ID or Amazon
              URL, and choose Add and scrape.
            </li>
            <li>
              Wait for the scrape job to complete. Check that reference images
              were saved.
            </li>
            <li>
              Open <Link to="/generation">Generation</Link>, choose the product
              and image slots, then queue the job.
            </li>
            <li>
              Review every saved image in the product page or{" "}
              <Link to="/images">Image library</Link>. Approve accurate images
              or reject them with correction notes.
            </li>
            <li>
              Download reviewed images. Upload decisions remain with the
              operator.
            </li>
          </ol>
        </Panel>
        <Panel title="Chrome and Gemini">
          <p>
            Existing browser mode attaches to a local Chrome DevTools Protocol
            endpoint. The automation does not create that endpoint in a normal
            browser window.
          </p>
          <p>
            Confirm the configured endpoint is reachable and the Gemini tab is
            already signed in. The dashboard reports reachability separately
            from account authentication.
          </p>
          <p>
            Isolated mode launches a separate automation profile. Select it
            explicitly in <Link to="/settings">Settings</Link> if that is the
            intended workflow.
          </p>
          <p className="muted">
            A reachable browser is not a successful generation test.
          </p>
        </Panel>
        <Panel title="Pause, cancel and retry">
          <p>
            Jobs run through one worker so browser sessions and output writes do
            not overlap.
          </p>
          <p>
            Pause and cancel take effect at a safe checkpoint. An image request
            already submitted to Gemini can finish before the worker stops.
          </p>
          <p>
            Retry queues remaining work. Successful saved images are reused
            unless Replace completed images is selected.
          </p>
          <p>
            After a server restart, inspect interrupted jobs and retry
            deliberately. Submission uncertainty is reported instead of silently
            sending the same generation again.
          </p>
        </Panel>
        <Panel title="What completion means">
          <p>
            Technical completion means an output was saved and passed the
            configured file checks. It does not prove an exact garment, face,
            pattern, product claim, or marketplace policy match.
          </p>
          <p>
            Human approval is recorded separately. Replacing or editing an
            output invalidates its previous review.
          </p>
          <p>
            Watermark engine results distinguish removed, no mark detected,
            disabled, skipped and error. Review the recorded detail instead of
            assuming every output is clean.
          </p>
        </Panel>
        <Panel title="Troubleshooting">
          <dl className="help-list">
            <dt>API cannot be reached</dt>
            <dd>
              Start the backend, confirm its address and allowed dashboard
              origin, then reconnect using the current local token.
            </dd>
            <dt>Scrape failed</dt>
            <dd>
              Read the recorded error. Check the ASIN and whether Amazon
              presented an interstitial or captcha.
            </dd>
            <dt>No generated image</dt>
            <dd>
              Inspect the job error and Gemini session. Resolve sign-in,
              reference upload, or selector issues before retrying.
            </dd>
            <dt>Settings will not save</dt>
            <dd>
              Finish, cancel or resolve unfinished jobs. Validation errors
              identify the value that needs correction.
            </dd>
          </dl>
        </Panel>
        <Panel title="Data and access">
          <p>
            The API token authorizes local operations. It stays in session
            storage and is sent only in request headers. Image previews use
            authenticated downloads, not token-bearing URLs.
          </p>
          <p>
            Product metadata, images, manifests, and job history stay in the
            server's configured directories. The dashboard shows those actual
            records.
          </p>
          <p>
            Do not share the API token or expose a Chrome debugging endpoint to
            the internet.
          </p>
        </Panel>
      </div>
    </>
  );
}
