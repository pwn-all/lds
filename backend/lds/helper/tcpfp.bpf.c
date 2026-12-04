// SPDX-License-Identifier: GPL-2.0
/* Local Device Studio: a profile's TCP SYN with the TCP option layout of the OS the profile presents
 * (lds.network.tcpfp). tc egress (clsact, direct-action) on the tunnel device of
 * the profile's network namespace. lds-helper compiles it with clang -target bpf and
 *   -DLDS_LAYOUT=1  Windows: mss,nop,ws,nop,nop,sok              (from Linux's mss,nop,nop,sok,nop,ws; timestamps off)
 *   -DLDS_LAYOUT=2  macOS/iOS: mss,nop,ws,nop,nop,ts,sok,eol,eol  (from Linux's mss,sok,ts,nop,ws; 4 bytes longer)
 *                   and, over IPv4, the IP ID 0 Apple's SYNs carry (Linux's is per connection, not 0)
 *   -DLDS_L2=N      bytes before the IP header (0 on WireGuard and tun devices, 14 on Ethernet)
 *
 * The kernel chooses every value itself: TTL, window, window scale, MSS, timestamps and SACK come from lds-helper's
 * sysctls and route window clamp in the namespace, so the connection keeps the window scale it announced. This program
 * only moves the kernel's own options into the other OS's order and padding. A SYN whose options are not exactly what
 * those settings make (TCP Fast Open, MD5, MPTCP, data on the SYN) leaves unchanged.
 *
 * No headers: the few uapi constants and helper ids are declared here (include/uapi/linux/bpf.h), so building needs
 * clang only. Little-endian BPF (x86-64, arm64 hosts).
 */
typedef unsigned char __u8;
typedef unsigned short __u16;
typedef unsigned int __u32;
typedef unsigned long long __u64;

struct __sk_buff {  // the leading fields of the uapi struct: the verifier checks ctx accesses by offset
	__u32 len;
	__u32 pkt_type;
	__u32 mark;
	__u32 queue_mapping;
	__u32 protocol;
};

#define SEC(name) __attribute__((section(name), used))
#define HELPER static __attribute__((unused))  // Windows' layout needs fewer
HELPER long (*bpf_skb_store_bytes)(struct __sk_buff *, __u32, const void *, __u32, __u64) = (void *)9;
HELPER long (*bpf_l3_csum_replace)(struct __sk_buff *, __u32, __u64, __u64, __u64) = (void *)10;
HELPER long (*bpf_l4_csum_replace)(struct __sk_buff *, __u32, __u64, __u64, __u64) = (void *)11;
HELPER long (*bpf_skb_load_bytes)(const struct __sk_buff *, __u32, void *, __u32) = (void *)26;
HELPER long long (*bpf_csum_diff)(void *, __u32, void *, __u32, __u32) = (void *)28;
HELPER long (*bpf_skb_change_tail)(struct __sk_buff *, __u32, __u64) = (void *)38;

#define BPF_F_PSEUDO_HDR (1ULL << 4)
#define TC_ACT_OK 0
#define TC_ACT_SHOT 2  // a SYN half rewritten is dropped: the kernel sends it again
#define BE16(x) ((__u16)__builtin_bswap16(x))

#ifndef LDS_L2
#define LDS_L2 0
#endif
#if LDS_LAYOUT == 1
#define OLD 12  // option bytes the kernel writes
#define NEW 12  // option bytes of the presented OS
#elif LDS_LAYOUT == 2
#define OLD 20
#define NEW 24
#else
#error "LDS_LAYOUT must be 1 (Windows) or 2 (macOS/iOS)"
#endif

SEC("tc") int lds_tcpfp(struct __sk_buff *skb)
{
	__u8 ip[40];
	__u8 th[20 + OLD] __attribute__((aligned(4)));
	__u8 w[NEW] __attribute__((aligned(4)));  // the new options
	__u32 tcp, v6;

	if (skb->protocol == BE16(0x0800)) {
		if (bpf_skb_load_bytes(skb, LDS_L2, ip, 20) || ip[0] >> 4 != 4 || ip[9] != 6 || (ip[6] & 0x3f) || ip[7])
			return TC_ACT_OK;  // not TCP, or a fragment
		tcp = LDS_L2 + (ip[0] & 0xf) * 4;
		v6 = 0;
	} else if (skb->protocol == BE16(0x86dd)) {
		if (bpf_skb_load_bytes(skb, LDS_L2, ip, 40) || ip[0] >> 4 != 6 || ip[6] != 6)
			return TC_ACT_OK;  // not TCP right after the IPv6 header
		tcp = LDS_L2 + 40;
		v6 = 1;
	} else {
		return TC_ACT_OK;
	}
	// a SYN (not SYN-ACK) whose header is exactly the kernel's layout, with no data after it
	if (skb->len != tcp + 20 + OLD || bpf_skb_load_bytes(skb, tcp, th, 20 + OLD) || (th[13] & 0x12) != 0x02 ||
	    th[12] >> 4 != (20 + OLD) / 4)
		return TC_ACT_OK;
	__u8 *o = th + 20;
#if LDS_LAYOUT == 1
	// Linux: [mss 02 04 xx xx][nop nop sok 01 01 04 02][nop ws 01 03 03 s]
	if (o[0] != 2 || o[1] != 4 || o[4] != 1 || o[5] != 1 || o[6] != 4 || o[7] != 2 || o[8] != 1 || o[9] != 3 ||
	    o[10] != 3)
		return TC_ACT_OK;
	// Windows: [mss][nop ws][nop nop sok]. The same 16-bit words in another order: the checksum does not change.
	for (int i = 0; i < 4; i++) {
		w[i] = o[i];
		w[4 + i] = o[8 + i];
		w[8 + i] = o[4 + i];
	}
	(void)v6;
	if (bpf_skb_store_bytes(skb, tcp + 20, w, NEW, 0))
		return TC_ACT_OK;
#else
	// Linux: [mss 02 04 xx xx][sok ts 04 02 08 0a][tsval][tsecr][nop ws 01 03 03 s]
	if (o[0] != 2 || o[1] != 4 || o[4] != 4 || o[5] != 2 || o[6] != 8 || o[7] != 10 || o[16] != 1 || o[17] != 3 ||
	    o[18] != 3)
		return TC_ACT_OK;
	// Apple: [mss][nop ws][nop nop ts 01 01 08 0a][tsval][tsecr][sok eol eol 04 02 00 00]
	for (int i = 0; i < 4; i++) {
		w[i] = o[i];
		w[4 + i] = o[16 + i];
		w[12 + i] = o[8 + i];
		w[16 + i] = o[12 + i];
	}
	w[8] = 1, w[9] = 1, w[10] = 8, w[11] = 10;
	w[20] = 4, w[21] = 2, w[22] = 0, w[23] = 0;
	__u8 n[4] __attribute__((aligned(4))) = {((20 + NEW) / 4) << 4 | (th[12] & 0x0f), th[13], th[14], th[15]};
	// the doff/flags/window word and the options, old against new: the checksum's change outside the pseudo-header
	// (with CHECKSUM_PARTIAL, as TCP sends, bpf_l4_csum_replace leaves that part to whoever sums the packet)
	long long diff = bpf_csum_diff(th + 12, 4, n, 4, bpf_csum_diff(o, OLD, w, NEW, 0));
	if (diff < 0 || bpf_skb_change_tail(skb, skb->len + NEW - OLD, 0))
		return TC_ACT_OK;  // the TCP header is the packet's tail: the device's csum_start stays where it was
	if (bpf_skb_store_bytes(skb, tcp + 12, n, 1, 0) || bpf_skb_store_bytes(skb, tcp + 20, w, NEW, 0) ||
	    bpf_l4_csum_replace(skb, tcp + 16, 0, diff, 0) ||
	    bpf_l4_csum_replace(skb, tcp + 16, BE16(20 + OLD), BE16(20 + NEW), BPF_F_PSEUDO_HDR | 2))
		return TC_ACT_SHOT;
	if (v6) {
		__u16 len = BE16(BE16(*(__u16 *)(ip + 4)) + NEW - OLD);  // payload length
		if (bpf_skb_store_bytes(skb, LDS_L2 + 4, &len, 2, 0))
			return TC_ACT_SHOT;
	} else {
		__u16 old = *(__u16 *)(ip + 2), len = BE16(BE16(old) + NEW - OLD);  // total length
		__u16 id = *(__u16 *)(ip + 4), zero = 0;  // the IP ID, 0 on Apple's SYNs
		if (bpf_l3_csum_replace(skb, LDS_L2 + 10, old, len, 2) || bpf_skb_store_bytes(skb, LDS_L2 + 2, &len, 2, 0) ||
		    bpf_l3_csum_replace(skb, LDS_L2 + 10, id, zero, 2) || bpf_skb_store_bytes(skb, LDS_L2 + 4, &zero, 2, 0))
			return TC_ACT_SHOT;
	}
#endif
	return TC_ACT_OK;
}

char _license[] SEC("license") = "GPL";
