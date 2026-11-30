# Plain application image: observability comes from the ADOT Java agent that the init container
# copies into a shared volume at runtime (loaded through JAVA_TOOL_OPTIONS).
FROM public.ecr.aws/docker/library/maven:3.9-eclipse-temurin-21 AS build
WORKDIR /build
COPY services/pricing-svc/pom.xml .
RUN mvn -q -B dependency:go-offline
COPY services/pricing-svc/src ./src
RUN mvn -q -B -DskipTests package

FROM public.ecr.aws/docker/library/eclipse-temurin:21-jre
WORKDIR /app
COPY --from=build /build/target/pricing-svc.jar ./pricing-svc.jar
USER 1000
EXPOSE 8080
CMD ["java", "-jar", "pricing-svc.jar"]
