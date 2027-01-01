package top.focess.veto.agent.capability;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.net.InetAddress;
import org.junit.jupiter.api.Test;

class NetworkEgressCapabilityImplTest {
    @Test
    void rejectsThisNetworkAndCarrierSharedAddressRanges() throws Exception {
        assertTrue(
                NetworkEgressCapabilityImpl.isPrivateAddress(
                        InetAddress.getByAddress(new byte[] {0, 1, 2, 3})));
        assertTrue(
                NetworkEgressCapabilityImpl.isPrivateAddress(
                        InetAddress.getByAddress(new byte[] {100, 64, 0, 1})));
        assertTrue(
                NetworkEgressCapabilityImpl.isPrivateAddress(
                        InetAddress.getByAddress(new byte[] {100, 127, (byte) 255, (byte) 254})));
        assertFalse(
                NetworkEgressCapabilityImpl.isPrivateAddress(
                        InetAddress.getByAddress(new byte[] {100, 63, 0, 1})));
        assertFalse(
                NetworkEgressCapabilityImpl.isPrivateAddress(
                        InetAddress.getByAddress(new byte[] {100, (byte) 128, 0, 1})));
    }
}
