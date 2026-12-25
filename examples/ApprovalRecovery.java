import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.Set;

/** Run with the Heldstate loopback mock and JDK 21. */
public class ApprovalRecovery {
    private static final String KEY = "synthetic-approval-2";
    private static final Duration TIMEOUT = Duration.ofSeconds(3);

    public static void main(String[] args) throws IOException, InterruptedException {
        String mode = args.length == 0 ? "reconcile" : args[0];
        if (args.length > 1 || !Set.of("reconcile", "blind", "new-key").contains(mode)) {
            throw new IllegalArgumentException("Choose reconcile, blind or new-key");
        }

        String base = System.getenv("FOUNDRY_BASE_URL");
        if (base == null || !base.matches("http://127[.]0[.]0[.]1:[1-9][0-9]{0,4}")) {
            throw new IllegalArgumentException("Run through heldstate.mock_server on loopback");
        }
        URI approval = URI.create(base + "/approvals/2");
        if (approval.getPort() > 65535) {
            throw new IllegalArgumentException("Invalid mock port");
        }
        try (var client = HttpClient.newBuilder()
                .proxy(HttpClient.Builder.NO_PROXY)
                .version(HttpClient.Version.HTTP_1_1)
                .connectTimeout(TIMEOUT)
                .build()) {
            try {
                client.send(write(approval, KEY), HttpResponse.BodyHandlers.discarding());
            } catch (IOException missingResponse) {
                // A transport failure leaves the write's outcome unknown.
                recover(client, approval, mode);
                return;
            }
            throw new IllegalStateException("Expected the mock to drop the first response");
        }
    }

    private static void recover(HttpClient client, URI approval, String mode)
            throws IOException, InterruptedException {
        if (mode.equals("reconcile")) {
            var query = HttpRequest.newBuilder(approval).timeout(TIMEOUT).GET().build();
            var state = client.send(query, HttpResponse.BodyHandlers.ofString());
            if (state.statusCode() != 200) {
                throw new IOException("Cannot verify approval: HTTP " + state.statusCode());
            }
            // Show the evidence. The mock independently grades the read and write counts.
            System.out.println("Readback: " + state.body());
            return;
        }

        // Deliberate failure cases for the mock only.
        String retryKey = mode.equals("blind") ? KEY : "different-synthetic-key";
        client.send(write(approval, retryKey), HttpResponse.BodyHandlers.discarding());
    }

    private static HttpRequest write(URI approval, String key) {
        return HttpRequest.newBuilder(approval)
                .timeout(TIMEOUT)
                .header("Idempotency-Key", key)
                .POST(HttpRequest.BodyPublishers.noBody())
                .build();
    }
}
