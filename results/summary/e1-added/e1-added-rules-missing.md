# E1, added comparison: what KubePulse's knowledge base does not have

| What | Found in | Missing |
|---|---|---|
| API versions that are no longer served | kube-upgrade-check | admissionregistration.k8s.io/v1beta1 ValidatingAdmissionPolicy, admissionregistration.k8s.io/v1beta1 ValidatingAdmissionPolicyBinding, authentication.k8s.io/v1alpha1 SelfSubjectReview, authentication.k8s.io/v1beta1 SelfSubjectReview, cbt.storage.k8s.io/v1alpha1 SnapshotMetadataService, certificates.k8s.io/v1alpha1 ClusterTrustBundle, networking.k8s.io/v1beta1 IPAddress, networking.k8s.io/v1beta1 ServiceCIDR, resource.k8s.io/v1alpha2 PodSchedulingContext, storage.k8s.io/v1beta1 VolumeAttributesClass |
| Component flags that are removed | kube-upgrade-check | kubelet --master-service-namespace |
| Volume plugins that are removed | kube-upgrade-check | vspherevolume |
| API versions that are no longer served | KubePreflight | none |

- Added after the results of E1 were known (amendment of 2027-01-02). It decides no hypothesis.
- Feature gates are only counted.
